-- biomech_sim_core catalog schema (PostgreSQL >= 16)
-- Reference DDL. In practice, manage changes with Alembic migrations generated
-- from this file; keep this file as the human/agent-readable source of truth.
--
-- Mirrors the pydantic models in src/biomech_sim_core/models/. If you change one, change both
-- (tests/test_schema_sync.py should eventually enforce this).

BEGIN;

-- Trigram matching for the dashboard's fuzzy search (ADR-0014). Enabling an extension
-- needs a superuser once per database; pg_trgm ships with standard Postgres builds.
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- ---------------------------------------------------------------- enums
CREATE TYPE phi_level       AS ENUM ('identified', 'limited', 'deidentified', 'synthetic');
CREATE TYPE agent_kind      AS ENUM ('person', 'software', 'organization');
CREATE TYPE activity_status AS ENUM ('running', 'succeeded', 'failed');
CREATE TYPE blob_state      AS ENUM ('present', 'evicted');
CREATE TYPE artifact_kind   AS ENUM (
    'image', 'segmentation', 'surface', 'cad', 'mesh', 'model_definition',
    'simulation_result', 'table', 'log', 'experiment', 'other'
);

-- ---------------------------------------------------------------- study / subject
CREATE TABLE study (
    id            uuid PRIMARY KEY,
    slug          text NOT NULL UNIQUE,
    title         text NOT NULL,
    irb_protocol  text,
    max_phi_level phi_level NOT NULL DEFAULT 'deidentified',
    anatomical_regions text[] NOT NULL DEFAULT '{knee}',
    facial_reidentification_reviewed boolean NOT NULL DEFAULT false,
    agreements    text[] NOT NULL DEFAULT '{}',   -- DUA / data transfer agreement refs
    created_at    timestamptz NOT NULL DEFAULT now(),
    CHECK (max_phi_level <> 'identified'),
    -- head/neck studies need an explicit facial re-identification review (ADR-0006)
    CHECK (facial_reidentification_reviewed OR NOT anatomical_regions &&
           ARRAY['head','face','skull','jaw','tmj','neck','cervical_spine','shoulder_with_neck'])
);

-- No PHI here. pseudonym <-> identity lives in the restricted intake zone.
CREATE TABLE subject (
    id         uuid PRIMARY KEY,
    study_id   uuid NOT NULL REFERENCES study(id),
    pseudonym  text NOT NULL,
    source     text NOT NULL DEFAULT 'human',
    attributes jsonb NOT NULL DEFAULT '{}',
    UNIQUE (study_id, pseudonym)
);

-- ---------------------------------------------------------------- agents / environments
CREATE TABLE agent (
    id       uuid PRIMARY KEY,
    kind     agent_kind NOT NULL,
    name     text NOT NULL,
    orcid    text,
    username text UNIQUE
);

-- Content-addressed: id = sha256 of the canonical JSON of the environment.
CREATE TABLE software_environment (
    id               text PRIMARY KEY,
    python_version   text NOT NULL,
    platform         text NOT NULL,
    packages         jsonb NOT NULL,      -- {"SimpleITK": "2.4.0", ...}
    tools            jsonb NOT NULL DEFAULT '[]',  -- [{"name":"febio4","version":"4.8"}]
    container_image  text,
    container_digest text,
    git              jsonb,
    created_at       timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- provenance
CREATE TABLE workflow_run (
    id               uuid PRIMARY KEY,
    study_id         uuid NOT NULL REFERENCES study(id),
    engine           text NOT NULL,
    workflow_name    text NOT NULL,
    workflow_version text,
    started_at       timestamptz NOT NULL,
    ended_at         timestamptz,
    ro_crate_uri     text,
    -- ADR-0015: why it ran, and why it is a draft ('{}' = record run; NULL = recorded
    -- before ADR-0015, treated as a draft). Only record runs' outputs may be cited.
    purpose          text CHECK (purpose IN ('production', 'verification', 'calibration', 'validation', 'exploratory')),
    draft_reasons    text[],
    -- ADR-0019: how it ended, for everything the run made. records_outcome and no outcome:
    -- still running or killed. Nothing of an aborted or unfinished run may be cited.
    records_outcome  boolean NOT NULL DEFAULT false,
    outcome          text CHECK (outcome IN ('completed', 'failed', 'aborted')),
    outcome_note     text
);

CREATE TABLE activity (
    id                uuid PRIMARY KEY,
    study_id          uuid NOT NULL REFERENCES study(id),
    name              text NOT NULL,
    activity_type     text NOT NULL,  -- values: Activity.activity_type (models/provenance.py)
    workflow_run_id   uuid REFERENCES workflow_run(id),
    subject_id        uuid REFERENCES subject(id),    -- the subject it ran for (None: study level)
    agent_id          uuid REFERENCES agent(id),
    environment_id    text REFERENCES software_environment(id),
    parameters        jsonb NOT NULL DEFAULT '{}',
    parameters_digest text NOT NULL,
    status            activity_status NOT NULL,
    started_at        timestamptz NOT NULL,
    ended_at          timestamptz,
    host              text,
    code_ref          text,
    error             text
);
CREATE INDEX activity_cache_key ON activity (name, parameters_digest, environment_id);

-- ---------------------------------------------------------------- blobs / artifacts
-- Bytes. 'evicted' = bytes deleted by GC but the record (and lineage) is kept,
-- so we can still answer "what was this?" and re-derive it if needed.
CREATE TABLE blob (
    digest     text PRIMARY KEY CHECK (digest ~ '^sha256:[0-9a-f]{64}$'),
    size_bytes bigint NOT NULL CHECK (size_bytes >= 0),
    state      blob_state NOT NULL DEFAULT 'present',
    created_at timestamptz NOT NULL DEFAULT now(),
    evicted_at timestamptz
);

CREATE TABLE artifact (
    id           uuid PRIMARY KEY,
    study_id     uuid NOT NULL REFERENCES study(id),
    subject_id   uuid REFERENCES subject(id),
    name         text NOT NULL,
    kind         artifact_kind NOT NULL,
    digest       text NOT NULL REFERENCES blob(digest),
    size_bytes   bigint NOT NULL,
    format       text NOT NULL,
    suffix       text,                               -- e.g. '.nii.gz'
    phi_level    phi_level NOT NULL,
    metadata     jsonb NOT NULL,
    generated_by uuid REFERENCES activity(id),       -- PROV wasGeneratedBy
    labels       jsonb NOT NULL DEFAULT '{}',
    created_at   timestamptz NOT NULL DEFAULT now(),
    deleted_at   timestamptz,                        -- soft delete (tombstone)
    CHECK (phi_level <> 'identified'),
    CHECK (metadata->>'kind' = kind::text)
);
CREATE INDEX artifact_digest       ON artifact (digest);
CREATE INDEX artifact_subject_kind ON artifact (subject_id, kind);
CREATE INDEX artifact_generated_by ON artifact (generated_by);
CREATE INDEX artifact_metadata_gin ON artifact USING gin (metadata jsonb_path_ops);

-- PROV used. position keeps Activity.inputs in order (release manifests hash it).
CREATE TABLE activity_input (
    activity_id uuid NOT NULL REFERENCES activity(id),
    position    int  NOT NULL,
    artifact_id uuid NOT NULL REFERENCES artifact(id),
    role        text NOT NULL,
    PRIMARY KEY (activity_id, position)
);
CREATE INDEX activity_input_artifact ON activity_input (artifact_id);

-- Artifacts are immutable except for labels and the tombstone.
CREATE FUNCTION artifact_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.id, NEW.digest, NEW.metadata, NEW.generated_by, NEW.kind, NEW.phi_level)
       IS DISTINCT FROM
       (OLD.id, OLD.digest, OLD.metadata, OLD.generated_by, OLD.kind, OLD.phi_level) THEN
        RAISE EXCEPTION 'artifacts are immutable; register a new artifact instead';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER artifact_immutable BEFORE UPDATE ON artifact
    FOR EACH ROW EXECUTE FUNCTION artifact_immutable();

-- ---------------------------------------------------------------- releases (GC pins)
CREATE TABLE release (
    id           uuid PRIMARY KEY,
    study_id     uuid NOT NULL REFERENCES study(id),
    name         text NOT NULL,
    description  text,
    pin_upstream boolean NOT NULL DEFAULT true,
    created_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (study_id, name)
);
CREATE TABLE release_member (
    release_id  uuid NOT NULL REFERENCES release(id),
    artifact_id uuid NOT NULL REFERENCES artifact(id),
    PRIMARY KEY (release_id, artifact_id)
);
-- Signatures over a release manifest (ADR-0016). Append-only, like everything else.
CREATE TABLE release_signature (
    release_id      uuid NOT NULL REFERENCES release(id),
    manifest_digest text NOT NULL CHECK (manifest_digest ~ '^sha256:[0-9a-f]{64}$'),
    signer          text NOT NULL,      -- principal in the study's allowed_signers file
    key_fingerprint text NOT NULL,      -- e.g. SHA256:...
    signature       text NOT NULL,      -- armored `ssh-keygen -Y sign` output
    signed_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (release_id, key_fingerprint)
);

-- ---------------------------------------------------------------- V&V40 credibility (ADR-0007)
CREATE TABLE context_of_use (
    id                     uuid PRIMARY KEY,
    study_id               uuid NOT NULL REFERENCES study(id),
    question_of_interest   text NOT NULL,
    context_of_use         text NOT NULL,
    quantities_of_interest text[] NOT NULL,
    risk                   jsonb NOT NULL,     -- ModelRisk
    created_at             timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE credibility_evidence (
    id                 uuid PRIMARY KEY,
    context_of_use_id  uuid NOT NULL REFERENCES context_of_use(id),
    factor             text NOT NULL,        -- CredibilityFactor
    goal_gradation     text NOT NULL,
    achieved_gradation text,
    rationale          text NOT NULL,
    assessed_by        uuid REFERENCES agent(id),
    assessed_at        timestamptz
);
CREATE TABLE credibility_evidence_activity (
    evidence_id uuid NOT NULL REFERENCES credibility_evidence(id),
    activity_id uuid NOT NULL REFERENCES activity(id),
    PRIMARY KEY (evidence_id, activity_id)
);
CREATE TABLE credibility_evidence_artifact (
    evidence_id uuid NOT NULL REFERENCES credibility_evidence(id),
    artifact_id uuid NOT NULL REFERENCES artifact(id),
    PRIMARY KEY (evidence_id, artifact_id)
);

-- ---------------------------------------------------------------- audit log
-- Append-only record of reads/exports/deletes (HIPAA-style accountability).
CREATE TABLE audit_event (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at          timestamptz NOT NULL DEFAULT now(),
    actor       text NOT NULL,       -- db role or agent username
    action      text NOT NULL,       -- 'read', 'export', 'tombstone', 'gc_evict', ...
    artifact_id uuid,
    detail      jsonb NOT NULL DEFAULT '{}'
);
CREATE FUNCTION audit_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_event is append-only';
END $$;
CREATE TRIGGER audit_no_update BEFORE UPDATE OR DELETE ON audit_event
    FOR EACH ROW EXECUTE FUNCTION audit_append_only();
CREATE FUNCTION signature_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'release_signature is append-only (ADR-0016)';
END $$;
CREATE TRIGGER release_signature_no_update BEFORE UPDATE OR DELETE ON release_signature
    FOR EACH ROW EXECUTE FUNCTION signature_append_only();

-- ---------------------------------------------------------------- lineage queries
-- Everything an artifact was derived from (transitively).
CREATE FUNCTION upstream_artifacts(target uuid)
RETURNS TABLE (artifact_id uuid, depth int) LANGUAGE sql STABLE AS $$
    WITH RECURSIVE up(artifact_id, depth) AS (
        SELECT ai.artifact_id, 1
          FROM artifact a JOIN activity_input ai ON ai.activity_id = a.generated_by
         WHERE a.id = target
        UNION
        SELECT ai.artifact_id, up.depth + 1
          FROM up
          JOIN artifact a        ON a.id = up.artifact_id
          JOIN activity_input ai ON ai.activity_id = a.generated_by
    )
    SELECT artifact_id, min(depth) FROM up GROUP BY artifact_id;
$$;

-- Everything derived from an artifact (impact analysis: "this segmentation was wrong").
CREATE FUNCTION downstream_artifacts(target uuid)
RETURNS TABLE (artifact_id uuid, depth int) LANGUAGE sql STABLE AS $$
    WITH RECURSIVE down(artifact_id, depth) AS (
        SELECT a.id, 1
          FROM activity_input ai JOIN artifact a ON a.generated_by = ai.activity_id
         WHERE ai.artifact_id = target
        UNION
        SELECT a.id, down.depth + 1
          FROM down
          JOIN activity_input ai ON ai.artifact_id = down.artifact_id
          JOIN artifact a        ON a.generated_by = ai.activity_id
    )
    SELECT artifact_id, min(depth) FROM down GROUP BY artifact_id;
$$;

-- ---------------------------------------------------------------- search (ADR-0014)
-- Fuzzy search: `word_similarity(query, <text>)` / the `<%` operator over these
-- expressions (catalog.browse documents the ranking). Enum casts are not immutable,
-- so kinds are matched without an index; metadata text is matched by sequential scan,
-- which is fine at catalog sizes.
CREATE INDEX study_search_trgm    ON study        USING gin ((slug || ' ' || title) gin_trgm_ops);
CREATE INDEX subject_search_trgm  ON subject      USING gin (pseudonym gin_trgm_ops);
CREATE INDEX run_search_trgm      ON workflow_run USING gin (workflow_name gin_trgm_ops);
CREATE INDEX activity_search_trgm ON activity     USING gin (name gin_trgm_ops);
CREATE INDEX artifact_search_trgm ON artifact     USING gin ((name || ' ' || format) gin_trgm_ops);

COMMIT;
