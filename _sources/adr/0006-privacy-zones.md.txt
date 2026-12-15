# ADR-0006: Privacy zones and PHI handling

- **Status:** Proposed (review with IRB / privacy office)
- **Date:** 2026-11-18

## Decision
- **Intake zone** (restricted host/credentials): receives DICOM (Orthanc or XNAT),
  runs de-identification (RSNA CTP or XNAT DicomEdit profile), assigns study pseudonyms,
  holds the pseudonym<->identity key. Converts to NRRD. Only an "honest broker" role has access.
- **Research zone:** catalog + blobs + tables. Holds `deidentified`, `synthetic`, or
  `limited` (with DUA) data only. `identified` rejected by pydantic and DB CHECKs.
- De-identification is itself a tracked `Activity` (tool, version, profile) whose output
  enters the research catalog; its input reference stays in the intake zone.
- Head/neck: deface images; flag surfaces/meshes with `contains_facial_surface`;
  such artifacts get restricted access and are excluded from public releases by default.
- DICOM UIDs are not stored; only salted hashes (`series_uid_hash`) for dedupe.
- Subject attributes: coarse only (age bins, sex, side). No dates finer than year
  under Safe Harbor.
- Baseline controls: TLS everywhere, encryption at rest, Postgres roles
  (reader/writer/admin), append-only `audit_event`, backups, BAA with any cloud provider.

## Current practice (2026-11-19)
We do not currently receive identified data. External datasets (OpenKnee(s), KneeHub)
arrive de-identified via SimTK and enter through an `ingest` activity recording the
source project URL/DOI and version. The intake zone above is the design to adopt
*if* identified DICOM is ever received directly; until then it is not deployed.

## Open
Whether Expert Determination is needed (e.g. to keep exact dates for longitudinal studies).
