# ADR-0008: Storage locations and HPC operation (Kamiak, CougShare)

- **Status:** Proposed
- **Date:** 2026-11-18 (updated 2026-11-19)

## Context
- No budget for cloud object storage or compute yet.
- Current DVC remotes live on **CougShare**, a campus-IT-managed SMB file server
  (VPN required off campus).
- **Kamiak** (WSU, Slurm): 100 GB home, 500 GB no-cost lab folder
  (`/data/lab/<lab>`, more can be rented), scratch up to 10 TB with a 2-week
  lifetime; all storage visible from login and compute nodes.
- Kamiak does **not** support database hosting.
- Candidate Postgres hosts: (a) a rented WSU ITS virtual server; (b) the lab's existing
  VM (currently hosting Subversion); (c) a Windows compute workstation with a UPS but no
  RAID or redundant PSU, on a 1 Gbps link with occasional slowdowns.

## Decision
1. **Blob store = filesystem** (`LocalBlobStore`). No object store needed.
   - On Kamiak: blob root in lab storage, e.g. `/data/lab/<lab>/biomech_sim/blobs`;
     activity workdirs in scratch (`Tracker(scratch_root=$SCRATCH/...)`).
   - Lab-side: CougShare SMB mount can hold a second copy / archive tier.
     Verify on the real mount: atomic `os.replace`, and that read-only chmod works
     (on SMB it may be a no-op - immutability then relies on the catalog + digests).
2. **Catalog = PostgreSQL off-cluster**, in order of preference:
   1. **WSU ITS rented VM** - managed hardware, backups, uptime. Sizing is modest: the
      catalog holds metadata only (blobs never pass through it); 2 vCPU, 4-8 GB RAM and
      ~50 GB disk should last a long time.
   2. **Existing lab VM** (SVN host), if it has capacity and is itself backed up.
   3. **Windows workstation** - last resort (single disk, no redundant PSU, shared
      with compute workloads). If used: Postgres for Windows or WSL2/Docker, and treat
      it as disposable - see backups.
   Whatever the host: nightly `pg_dump -Fc` to CougShare **and** Kamiak lab storage
   (dumps are small), keep N days, and test a restore periodically. Because jobs
   spool, a DB outage delays ingest but never blocks or loses simulations.
3. **Kamiak jobs always use `SpoolCatalog`** (write-only JSON records on lab storage);
   `ingest_spool()` runs from the login node or the lab server (cron/systemd timer).
   Works regardless of compute-node network policy, and survives DB downtime.
4. **Replication:** blobs are immutable and content-addressed, so sync between
   Kamiak and CougShare is a simple, safe `rsync --ignore-existing` (or rclone).
5. **Verify fixity:** a periodic job re-hashes a sample of blobs and compares to
   the catalog digest (bit-rot / incomplete copy detection).

## Open
- Is CougShare approved for the data classification we handle (de-identified
  vs limited data sets)? Confirm with WSU IT/privacy before placing anything
  other than de-identified data there.
- Can the ingest process reach the DB host from Kamiak's login/data-transfer node, or
  must ingest run on the DB host reading the spool over a mount/rsync? Either works.
