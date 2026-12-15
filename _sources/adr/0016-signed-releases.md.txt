# ADR-0016: Signed releases - SSH signatures over a release manifest

- **Status:** Accepted (owner, 2026-11-30)
- **Date:** 2026-11-30

## Context
- Releases (ADR-0015) are what papers, deliverables and V&V40 credibility evidence
  (ADR-0007) cite. The catalog is append-only and content-addressed, but nothing lets
  a reviewer *outside* the catalog check that the cited records are the ones the
  authors reviewed, or who approved them. A DB admin, a bad migration or a restored
  backup could change records without leaving a trace in the release itself.
- Prompted by looking at atomic.dev (a Git alternative that signs agent provenance,
  2026-11-30). Atomic itself does not fit: it tracks code, not data lineage, and is
  SaaS-only for now. Its useful idea is signing provenance, which is cheap here because
  everything is already content-addressed.
- TLS certificates (certbot / Let's Encrypt) solve a different problem: they prove a
  server owns a domain. They don't say whether a record is authentic.

## Decision
1. **Sign releases, not every activity.** Only record artifacts can be released
   (ADR-0015), so signatures land exactly where claims are made. Signing every
   activity adds key handling to compute nodes for little gain.
2. **What is signed: a release manifest** (`catalog.signing.release_manifest`). This
   is the canonical JSON (`canonical_json`) of:
   - the release;
   - its members, plus their upstream when `pin_upstream` (the default);
   - the activities that made them, with their agents, workflow runs and software
     environments.

   Artifact records carry content digests, so one signature over the manifest covers
   every byte the release cites. The format is versioned
   (`biomech-sim-release-manifest/1`).
3. **Mutable fields are excluded** (artifact `labels`; tombstones are not on the
   model). Relabelling never invalidates a signature, and GC never touches released
   bytes.
4. **Keys: the signer's own SSH key, via `ssh-keygen -Y sign`** with namespace
   `biomech-sim-release`.
   - No new infrastructure: OpenSSH is everywhere (clusters, laptops) and git already
     signs commits the same way. ssh-agent handles passphrases.
   - Each study repo keeps an `allowed_signers` file that maps principals (e.g. an
     email) to public keys, reviewed like any other commit.
   - Using a personal key, not a lab-wide one, keeps *who* signed.
5. **`ReleaseSignature` is append-only** (model + `release_signature` table, with a
   trigger that blocks UPDATE/DELETE).
   - A release may have several signatures, for example author then PI, but each key
     signs it at most once.
   - The catalog refuses a signature whose `manifest_digest` does not match the
     manifest rebuilt from its own records.
6. **Verification:**
   - `verify_release` rebuilds the manifest from the catalog and checks every
     signature against `allowed_signers`.
   - `export_signed_release` writes `<name>.manifest.json` plus `.sig` files for a
     publication bundle or RO-Crate. Anyone can then verify with plain
     `ssh-keygen -Y verify`, with no catalog and no Python.

## Consequences
+ Any later change to a cited record (digest, parameters, environment, lineage) makes
  the signature fail, and the error says which signer's manifest no longer matches.
+ Reviewers and regulators can verify a release offline with standard tools.
+ The cost is small: one function to build the manifest and two `ssh-keygen` calls.
- A signature proves the records are unchanged and who signed them. It does not prove
  the results are correct. Scientific acceptance stays a credibility-evidence review
  (ADR-0007).
- Key hygiene is now the signers' job. A lost key only stops future signing.
  - A **compromised** key means removing it from `allowed_signers` and re-signing the
    affected releases with a new key. Old signatures by that key should then be read
    as untrusted.
  - The git history of `allowed_signers` shows which keys were valid when.
- Changing the manifest format (new fields in the models) changes the manifest bytes.
  `MANIFEST_FORMAT` must be bumped, and verification of old releases must rebuild the
  old format. **Adding a field to `Artifact`, `Activity`, `WorkflowRun` or
  `SoftwareEnvironment` is therefore a signature-format change.** Defaults that appear
  in `model_dump` alter old manifests.
- **Follow-ups:**
  - Releases and signatures are not persisted yet: there is no spool record, and
    `PostgresCatalog` is a stub. Do both when the Postgres catalog is built.
  - A `release sign/verify` CLI.
  - Optionally, an RFC 3161 timestamp, to prove *when* something was signed
    independently of the signer's clock.

## Alternatives considered
- **Sigstore / cosign (keyless, OIDC):** no keys to manage, but it writes release
  metadata to a public transparency log. That needs a privacy review (ADR-0006), and
  the "who" is tied to an external identity provider. Rejected for now.
- **A lab-wide signing key on the catalog VM:** easier to verify, but it loses *who*
  approved, and anyone with server access can sign. Rejected.
- **GPG:** works, but brings its own keyrings and web-of-trust. SSH keys already
  exist for the cluster and GitHub. Rejected.
- **Signing every activity on compute nodes:** puts keys on shared HPC nodes and is
  mostly redundant with signing at release. Rejected.
- **Atomic (atomic.dev) as the provenance store:** it tracks code changes, not data
  lineage; it is hosted SaaS only; and it has no Python SDK or SQL. Rejected.
