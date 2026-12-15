# ADR-0008: Storage locations and HPC operation

- **Status:** Proposed
- **Date:** 2026-11-18 (updated 2026-11-19; generalized 2026-12-15)

## Context
The target is a typical academic group, not a cloud deployment:

- Cloud object storage and compute are not assumed (an S3-compatible blob store remains an option).
- A **campus file share** (SMB/NFS, managed by central IT, often VPN-only off campus),
  where data has historically lived (e.g. DVC remotes).
- A **shared Slurm cluster**: a small home quota, a group storage allocation visible
  from login and compute nodes, and large scratch space with a limited lifetime.
  Compute nodes may have no outbound network, and the cluster does **not** host
  databases.
- Candidate PostgreSQL hosts: (a) a rented virtual server from central IT; (b) an
  existing group VM; (c) a group workstation (no RAID, no redundant power, shared with
  compute workloads).

How one site maps onto this (names, paths, quotas) is kept outside the repo; see
"Adapting to your site" in the docs.

## Decision
1. **Blob store = filesystem** (`LocalBlobStore`). No object store needed.
   - On the cluster: blob root in group storage, `$BIOMECH_SIM_SHARED/biomech_sim/blobs`
     (`config/cluster.yaml`); activity workdirs in scratch
     (`$BIOMECH_SIM_SCRATCH/biomech_sim`).
   - The campus share can hold a second copy / archive tier.
     Verify on the real mount: atomic `os.replace`, and that read-only chmod works
     (on SMB it may be a no-op - immutability then relies on the catalog + digests).
2. **Catalog = PostgreSQL off-cluster**, in order of preference:
   1. **A central-IT virtual server** - managed hardware, backups, uptime. Sizing is
      modest: the catalog holds metadata only (blobs never pass through it); 2 vCPU,
      4-8 GB RAM and ~50 GB disk should last a long time.
   2. **An existing group VM**, if it has capacity and is itself backed up.
   3. **A workstation** - last resort (single disk, no redundant PSU, shared with
      compute workloads). If used: Postgres for Windows or WSL2/Docker, and treat it as
      disposable - see backups.
   Whatever the host: nightly `pg_dump -Fc` to the campus share **and** cluster group
   storage (dumps are small), keep N days, and test a restore periodically. Because
   jobs spool, a DB outage delays ingest but never blocks or loses simulations.
3. **Cluster jobs always use `SpoolCatalog`** (write-only JSON records in group storage);
   `ingest_spool()` runs from the login node or the DB host (cron/systemd timer).
   Works regardless of compute-node network policy, and survives DB downtime.
4. **Replication:** blobs are immutable and content-addressed, so sync between the
   cluster and the campus share is a simple, safe `rsync --ignore-existing` (or rclone).
5. **Verify fixity:** a periodic job re-hashes a sample of blobs and compares to
   the catalog digest (bit-rot / incomplete copy detection).

## Open (per site)
- Is the campus share approved for the data classification handled (de-identified vs
  limited data sets)? Confirm with the institution's IT/privacy office before placing
  anything other than de-identified data there.
- Can the ingest process reach the DB host from the cluster's login/data-transfer node,
  or must ingest run on the DB host reading the spool over a mount/rsync? Either works.
