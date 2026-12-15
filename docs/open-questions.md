# Open questions

Owner answers are inline; `>` blocks record the resulting decision. Agents: ask before assuming anything marked **Still open**.

1. **Anatomy scope:** will any study include head/neck imaging? (drives defacing + geometry PHI rules)
   We focus on the knee, but may extend to hip and shoulder. Neck and face could arise in future studies, so it may be good to always have a prompt/reminder.
   > **Resolved (2026-11-18):** `Study.anatomical_regions` + `facial_reidentification_reviewed`; head/neck regions are rejected (model + DB CHECK) until reviewed. ADR-0006.
2. **Compute:** which HPC cluster / scheduler? Is outbound network available on compute
   nodes (affects whether activities can write to Postgres directly or must spool & sync)?
   Owner: a shared university Slurm cluster; no budget for cloud storage or compute (S3/EC2 remain an option). The cluster does not host databases.
   > **Resolved:** Slurm cluster; Postgres lives off-cluster, and cluster jobs always use `SpoolCatalog`, ingested from the login node or the DB host. ADR-0008.
3. **Storage:** where do blobs live at lab tier (NAS path, institutional S3, cloud)? Budget?
   Owner: DVC remotes currently live on a campus-IT file share (SMB); no budget allocated for storage; the cluster's group storage is an option. Postgres host options: a rented central-IT VM, an existing group VM, or a compute workstation as a last resort.
   > **Proposed:** filesystem blob store in cluster group storage; the campus share as replica/archive. Central-IT VM first for Postgres; the catalog is metadata only (small), so a modest VM suffices. ADR-0008.
   > **Still open (per site):** is the campus share approved for the data classification? VM cost/specs. Each site records its answers outside this repo ("Adapting to your site").
4. **Multi-site:** single lab or multi-institution sharing? (federation, auth/SSO)
   Some projects will be internal while others multi-institutional. We are part of the KneeHub project, which has one foreign collaborator from New Zealand.
   > **Proposed:** share frozen `Release`s exported as RO-Crate (de-identified only) - e.g. via SimTK for KneeHub - rather than federating the live catalog. Record DUAs/transfer agreements in `Study.agreements`.
   > **Still open:** whether collaborators need *write* access to a shared catalog (would require auth/SSO + hosted service).
5. **Regulatory:** any FDA-facing work needing V&V40 credibility packages?
   Yes, V&V40 is important often in our work.
   > **Resolved:** credibility models + tables. ADR-0007.
6. **Intake:** is there an existing PACS/research imaging service (XNAT?) at the institution?
   I doubt it. We collaborate often with the Cleveland Clinic, which likely does have something in place.
   Owner (2026-11-19): Cleveland Clinic has never sent data directly. For OpenKnee(s) and KneeHub, data was shared via SimTK after de-identification.
   > **Resolved:** no clinical intake zone for now. External data arrives already de-identified (e.g. SimTK projects) and is registered by an `ingest` activity whose agent is the source organisation/project, with the SimTK project URL/DOI and version in its parameters. Revisit ADR-0006 intake if we ever receive identified DICOM directly.
7. **Workflow engine:** confirm Snakemake vs. plain Python scripts vs. Prefect.
   I'm still unsure. Snakemake seems appealing since it can work with slurm as well as cloud. Plain Python is probably easier for me to grasp, but I also think it has more chance for human error.
   > **Proposed:** Snakemake for wiring + Slurm, plain-Python step functions inside. ADR-0009.
8. **Large outputs:** retention policy for raw .xplt once converted (evict after N days if reproducible?).
   I have a converter of xplt to hdf5 in my pyfebio project. I think we would need to verify content integrity though. It may have some problems with specialized objects like rigid bodies, connectors, and coodinate systems.
   > **Proposed:** keep .xplt until a fidelity check verifies the HDF5; review of pyfebio found object (rigid body/connector) data is not persisted yet. ADR-0010.
9. **UI:** is a web catalog browser needed (FastAPI + Girder-style UI / trame), or CLI + notebooks enough?
   I had a look at girder a while back. Given it is kitware it appeals to me, but I'm not sure if it is the right tool for the job. I use trame often for interactive web apps with 3-D visualization. This may be a nice tool for some studies, but a dashboard that enables searching, relationships queuries, etc. is probably for important on the browser side.
   > **Proposed (not yet an ADR):** a read-only FastAPI service over the catalog first (search, lineage, V&V40 queries; also usable from notebooks). Browser UI on top - trame is a reasonable choice given familiarity and lets 3-D previews of meshes/results sit next to lineage. Girder is a file/folder/metadata store; it would duplicate the catalog rather than complement it, so not recommended as the core.
   > **Decided (ADR-0014):** one trame app (search, tree, metadata, lineage, 3-D previews) over library query functions (`catalog.browse`); FastAPI only once a non-Python client needs it. Runs locally (campus-share mount + VPN) or hosted on the catalog VM.
