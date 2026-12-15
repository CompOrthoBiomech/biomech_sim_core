# Adapting to your site

The library, the study template and the reference workflows contain nothing specific to
one institution. Everything that differs between groups - cluster partitions, storage
paths, the machine FEBio runs on, where PostgreSQL lives - is supplied from outside the
study repository, in four places:

| What | Where it lives | Used by |
|---|---|---|
| Shared storage and scratch paths | environment variables `BIOMECH_SIM_SHARED`, `BIOMECH_SIM_SCRATCH` | `config/cluster.yaml` |
| Partition, account, cluster resources | a site Snakemake profile in `~/.config/snakemake/<site>/` | `--profile <site>` |
| The solver machine | an SSH alias `biomech-solver` in `~/.ssh/config` | `config/remote.yaml`, `profiles/remote` |
| The catalog database | `BIOMECH_SIM_DATABASE_URL` | `python -m biomech_sim_core.catalog.spool ingest` |

So a study repository can be public, cloned by a collaborator elsewhere, and run there
unchanged. The rest of this page covers each piece, then how a group keeps its own
settings (and notes for AI coding agents) under version control without publishing them.

## Storage paths

On a cluster, the Slurm profile reads `config/cluster.yaml` on top of
`config/config.yaml`:

```yaml
storage:
  blob_root: $BIOMECH_SIM_SHARED/biomech_sim/blobs
  spool_dir: $BIOMECH_SIM_SHARED/biomech_sim/spool
  delta_root: $BIOMECH_SIM_SHARED/biomech_sim/tables
  scratch_root: $BIOMECH_SIM_SCRATCH/biomech_sim
```

- `BIOMECH_SIM_SHARED`: storage every node sees and that is backed up, e.g. a
  group or project folder. The blob store, spool and results tables go there.
- `BIOMECH_SIM_SCRATCH`: fast scratch for FEBio's work folders. Anything left there is
  disposable; the results are already in the blob store.

Set both in your shell's startup file on the cluster, e.g.

```bash
export BIOMECH_SIM_SHARED=/path/to/group/storage
export BIOMECH_SIM_SCRATCH=/path/to/scratch/$USER
```

Every storage path in a study config may use `~` and `$VARIABLES`. A run stops at the
start if a variable is unset, rather than writing to a folder literally named
`$BIOMECH_SIM_SHARED`. On a workstation (`profiles/local`, `profiles/remote`) the
defaults in `config/config.yaml` keep everything under `.biomech_sim/` in the study.

## A site Snakemake profile

The study's `profiles/slurm` works on any Slurm cluster that needs no partition or
account. If yours does, don't edit the study's copy (it is shared by everyone who runs
the study); keep a site profile in your home folder instead. Snakemake finds a profile
named on the command line in `~/.config/snakemake/<name>/`:

```bash
mkdir -p ~/.config/snakemake/mysite
cp profiles/slurm/config.yaml ~/.config/snakemake/mysite/
# set slurm_partition / slurm_account (and resources) in that copy, then, from the study root:
uv run snakemake --profile mysite
uv run snakemake -s workflows/mesh_convergence.smk --profile mysite
```

Keep its `configfile` list as it is (`config/config.yaml`, `config/cluster.yaml`;
paths are relative to the study root) and its resources in step with the study's
profile. Run the main Snakemake process on a login node inside tmux or screen; it only
submits and watches jobs. Compute nodes never need database access ({doc}`adr/0008-storage-and-hpc`).

How FEBio is provided is also a site matter: `febio.executable` in `config/cluster.yaml`
is `febio4`, found on the compute nodes' `PATH` (put the `module load` in your shell
startup file), or set it to an absolute path or a container wrapper script.

## The solver machine

`profiles/remote` runs FEBio on another machine over SSH ({doc}`adr/0018-remote-solves-over-ssh`).
`config/remote.yaml` names it `biomech-solver`, an alias each user defines in their own
`~/.ssh/config`:

```text
Host biomech-solver
    HostName solver.example.edu
    User your-user-name
    IdentityFile ~/.ssh/id_ed25519
    BatchMode yes
```

If you already have an entry for the machine, add the alias to its `Host` line
(`Host my-workstation biomech-solver`). The login must work without a prompt:
`ssh biomech-solver true` should return at once.

## The catalog database

Spools are ingested into PostgreSQL with `python -m biomech_sim_core.catalog.spool ingest`,
which reads the connection from `--database-url` or `BIOMECH_SIM_DATABASE_URL`
({doc}`adr/0025-postgres-catalog-implementation`). Where that server runs is a site decision; ADR-0008
lists the usual options for a group without cloud services. Don't put passwords in a
study repository; use `~/.pgpass` or the environment.

## Keeping site settings and notes private

The pieces above are small files in a home folder. A group wants them identical on
every machine and for every member, which means version control - but not in the
public repositories. One way that works well:

1. A **private repository** for the group (e.g. `private-context`), with
   - `home/...`: files linked into each user's home at the same path - the site
     Snakemake profile (`home/.config/snakemake/<site>/config.yaml`), an environment
     file to source (`home/.config/biomech_sim/<site>.env`), notes on shared machines;
   - `<project>/...`: files linked into a checkout of that project, such as
     `biomech_sim_core/CLAUDE.local.md`;
   - a short `link.sh` that creates the symlinks, so a new machine is one clone and
     one command.
2. Each public repo **gitignores** whatever is linked into it (this repo ignores
   `CLAUDE.local.md`).
3. **Nothing secret** goes in either: no passwords, keys or tokens. Host names, paths
   and user names are fine in a repository private to the group. Notes that only
   matter to one person stay with that person.

### Context for AI coding agents

This repository's `CLAUDE.md` describes the project for coding agents, generically.
Claude Code also reads a gitignored `CLAUDE.local.md` next to it, and `@path` lines in it
import further files. That is the place for a group's context: which cluster and
partitions, the storage layout, the solver machine and how to treat it (shared? check
who is logged in before using all cores?), the owner's preferences, and the answers to
the per-site questions in {doc}`open-questions` and ADR-0008. Linked from the private
repository, it stays consistent across the group's machines while the public
instructions stay general. Other agents have similar files (e.g. `AGENTS.md`); the same
linking applies.

## Checklist for a new site

- [ ] `BIOMECH_SIM_SHARED` and `BIOMECH_SIM_SCRATCH` set on the cluster
- [ ] a site profile in `~/.config/snakemake/<site>/`, if the cluster needs a partition or account
- [ ] FEBio available on the compute nodes as `febio.executable` says
- [ ] `biomech-solver` alias in `~/.ssh/config`, if you solve on another machine
- [ ] a PostgreSQL host and `BIOMECH_SIM_DATABASE_URL` for whoever runs ingest
- [ ] the open per-site questions of ADR-0008 answered (data classification of the shared storage)
- [ ] the above kept in a private group repository, linked into place
