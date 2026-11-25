# Open questions

Owner answers are inline; `>` blocks record the resulting decision. Agents: ask before assuming anything marked **Still open**.

1. **Anatomy scope:** will any study include head/neck imaging? (drives defacing + geometry PHI rules)
   We focus on the knee, but may extend to hip and shoulder. Neck and face could arise in future studies, so it may be good to always have a prompt/reminder.
   > **Resolved (2026-11-18):** `Study.anatomical_regions` + `facial_reidentification_reviewed`; head/neck regions are rejected (model + DB CHECK) until reviewed. ADR-0006.
2. **Compute:** which HPC cluster / scheduler? Is outbound network available on compute
   nodes (affects whether activities can write to Postgres directly or must spool & sync)?
   We don't know yet. We can request access to the Kamiak cluster at Washington State University. We haven't budget for S3 storage or EC2 compute, but this may also be an option.
   > **Proposed:** Kamiak (Slurm). Compute nodes use `SpoolCatalog`, so network access is not required. ADR-0008.
   Owner (2026-11-19): Kamiak does not support database hosting.
   > **Resolved:** Postgres lives off-cluster; Kamiak jobs always use `SpoolCatalog`, ingested from the login node or the DB host. ADR-0008.
3. **Storage:** where do blobs live at lab tier (NAS path, institutional S3, cloud)? Budget?
   Currently, I store our DVC remotes on our Microsoft storage referred to as CougShare. I am not sure what platform that is built on. Again, we don't have budget specifically allocated for storage. Kamiak is again an option, there is documentation on the web.
   > **Proposed:** filesystem blob store on Kamiak lab storage; CougShare (campus-IT SMB server) as replica/archive. ADR-0008.
   Owner (2026-11-19): options are a rented WSU ITS virtual server; the existing lab VM (hosts Subversion); or a Windows compute workstation (UPS, but no RAID/redundant PSU; 1 Gbps network with occasional slowdowns) as a last resort.
   > **Proposed:** WSU ITS VM first, existing SVN VM second, Windows workstation last. The catalog is metadata only (small), so a modest VM suffices. ADR-0008.
   > **Still open:** is CougShare approved for our data classification? ITS VM cost/specs; does the SVN VM have spare capacity and backups?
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
   > **Decided (ADR-0014):** one trame app (search, tree, metadata, lineage, 3-D previews) over library query functions (`catalog.browse`); FastAPI only once a non-Python client needs it. Runs locally (CougShare mount + VPN) or hosted on the ITS VM.
