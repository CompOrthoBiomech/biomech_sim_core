# ADR-0007: V&V40 credibility evidence as first-class, linked records

- **Status:** Accepted
- **Date:** 2026-11-18

## Context
ASME V&V40 is frequently relevant to our work. Credibility reports are usually
assembled by hand from scattered files, after the fact.

## Decision
- Model `ContextOfUse` (question of interest, COU, QoIs, `ModelRisk`) and
  `CredibilityEvidence` (one per V&V40 factor: goal/achieved gradation, rationale)
  in `models/credibility.py`, with tables in `schema.sql`.
- Evidence **links** to activities (mesh-convergence runs = `verification`;
  comparisons to experiment = `validation`) and artifacts (comparator data, results).
- Mesh convergence, solver tolerance studies, and validation runs are ordinary
  tracked activities, so their software versions, parameters and inputs are
  captured automatically; the credibility record just points to them.
- When a COU assessment is final, create a `Release` of all evidence artifacts
  (`pin_upstream=True`) so GC can never evict them.

## Consequences
+ A V&V40 credibility matrix becomes a SQL query + report template.
+ Changing an upstream input (e.g. a corrected segmentation) can flag affected
  evidence via `downstream_artifacts()`.
- Gradation scales are factor- and organisation-specific; stored as free text for now.
- Future: report generator (Markdown/Docx) from a COU id.
