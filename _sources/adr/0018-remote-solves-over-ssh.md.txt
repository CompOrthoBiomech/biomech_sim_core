# ADR-0018: Remote FEBio solves over SSH

- **Status:** Accepted
- **Date:** 2026-12-03

## Context
A group often has a large workstation (here a Windows machine, 24 cores, 128 GB) that is
reachable over SSH but has no scheduler, so Snakemake's Slurm executor does not fit. Running FEBio there by hand
works, but leaves no provenance, so the study and the dashboard cannot use the result. A
single solve is no faster there than on the owner's workstation; the gains are memory, side
by side solves, and a free local machine.

## Decision
- **Only the FEBio solve is remote.** Snakemake, meshing, model building, conversion, the
  blob store and the catalog stay on the calling machine. `steps.febio.run` copies the
  model over, starts FEBio, waits, copies the plot file and log back, and records the
  activity as for a local solve (`biomech_sim_core.remote`). Rules are unchanged.
- **Where to solve is its own config section, `remote_febio`** (`config/remote.yaml`, added
  by `--profile profiles/remote`). It is not in `febio`, which is a rule parameter:
  changing machines must not make finished solves out of date.
- **Provenance.** The tool is the remote executable with its path and content hash. The
  activity's parameters have `remote`: SSH alias, computer name, OS, CPU, cores. Its `host`
  is the machine the step ran on, i.e. the calling one.
- **Integrity.** Files are compared by SHA-256 after each copy. The remote job folder is
  deleted only once the results are here and match.
- **Connections may drop.** Windows ends a session's processes with the session, so the
  job is started through WMI, outside it. Waiting and downloading resume when the
  connection is back, for up to `max_outage_minutes`.
- **Stopping works as for a local solve.** The remote job is watched by a process of its
  own. Ctrl-C in the terminal reaches it (Snakemake's worker threads get no signals), and
  it stops the remote job; so does losing its parent process.
- **Privacy (ADR-0006).** Only `deidentified` and `synthetic` models are copied unless
  `phi_levels` says otherwise.
- The remote job has below-normal priority, since someone may be working there.

## Consequences
+ A study switches machines with one flag, and results from either are equally traceable.
+ On 2026-12-03 FEBio 4.13.0 on both machines agreed to better than 1e-6 (stress, the same
  time steps). With different thread counts FEBio sometimes takes other time steps, on
  either machine, which changed stresses by about 0.1%.
- The calling machine must stay on. If it loses power, or an outage outlasts the limit, the
  remote job runs on and its folder (`febio_jobs/run_febio-<activity id>`) stays behind; the
  step has to be run again.
- Windows with PowerShell only. The PowerShell parts are tested against the real machine,
  not in the test suite.

## Alternatives considered
- **Run the whole workflow on the remote machine:** needs the study's storage, environment
  and code there too, and results copied back into the catalog.
- **A wrapper script as `febio.executable`:** no code in the core, but provenance would hash
  the wrapper instead of FEBio and not know the machine.
- **A Snakemake executor plugin:** jobs would need the whole Python environment there; only
  the solver is worth moving.
