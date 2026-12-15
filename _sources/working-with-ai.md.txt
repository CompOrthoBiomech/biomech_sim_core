# Working on a study: by hand or with an AI assistant

Everything in biomech_sim_core can be done by hand: a study is a git repository with
plain-text configuration, plain Python steps and a short list of commands. It also works
well with an AI coding assistant (an *agent* that can read the repository and run
commands, such as Claude Code) or a chatbot you paste things into. Both are fine, and
you can mix them; this page describes each.

## By hand

The day-to-day loop for a study, from its root folder:

| Task | Command or file |
|---|---|
| Change the subjects, labels, mesh or solver settings | `config/config.yaml` |
| Change the model itself | `steps/model_definition.py` |
| See what would run, without running it | `uv run snakemake --profile profiles/local -n` |
| Run it | `uv run snakemake --profile profiles/local` (or `profiles/remote`, `profiles/slurm`) |
| Try something without it counting | add `--config provenance='{purpose: exploratory}'` |
| Look at what was recorded | `uv run python -m biomech_sim_core.catalog.spool show .biomech_sim/spool` |
| Browse results, lineage and 3-D fields | `uv run biomech-sim-dashboard .` |
| Clean up superseded try-outs | `uv run python -m biomech_sim_core.maintenance gc . --superseded` (add `--execute`) |

The [walkthrough](walkthrough/index.md) goes through these on a real study. The
library protects you in the same way whichever route you take: files are never
overwritten, try-outs are marked as drafts, and a record run refuses to start from
uncommitted code.

## With an AI assistant

This project was itself developed largely with an AI coding agent, and its layout
helps one work safely:

- **The repository explains itself.** `CLAUDE.md` (read automatically by Claude Code;
  other agents read similar files such as `AGENTS.md`) lists the rules that must not
  be broken - files are immutable, every result records how it was made, no patient
  data, units and frames explicit - and the commands. The decision records
  ({doc}`adr/index`) give the *why*, so an agent can follow the design instead of
  guessing.
- **Mistakes are recoverable.** An agent's uncommitted edits can only produce *draft*
  results, nothing is overwritten, and clean-up is a dry run until you add `--execute`.
- **Everything is checkable.** Tests, a type checker, dry runs and the recorded
  provenance let the agent (and you) verify a change rather than trust it.

Things it does well here: explaining an unfamiliar part of the code or a failed run's
log; writing a new step around a tool you use ([](your-tools.md)); running dry runs,
tests and the workflow, and watching a long solve; summarising what a run recorded;
drafting an ADR for a decision you made; tidying documentation.

### Good practices

- **Give it your context, privately.** Group-specific facts - your cluster, storage,
  solver machine, how you like to work - go in a gitignored `CLAUDE.local.md`, kept in
  a private group repository and linked into place ([](site.md)). The public
  `CLAUDE.md` stays general.
- **Keep the science yours.** The model (`steps/model_definition.py`), material
  parameters, loads and what counts as converged are research decisions. Let the agent
  propose and implement, but decide them yourself, and record significant ones as an
  ADR.
- **Review before it counts.** Read the diff before committing; let the agent commit
  or push only when you ask. Only committed code makes *record* results, so nothing an
  agent tries can be cited by accident.
- **Tell it your rules for long runs.** For example: when to stop a solve that is
  stalling, whether the solver machine is shared (check who is logged in before using
  all cores), how long to wait between checks. Write these in `CLAUDE.local.md` so
  they hold in every session.
- **Ask it to verify, not assert.** "Run the tests and the dry run", "show me the
  numbers from the recorded results", "check the provenance of this mesh" - the
  answers then come from the study, not from memory.
- **Never give it patient data.** The catalog refuses identified data, but an
  assistant connected to an outside service must not see it either: only de-identified
  or synthetic data in the study. For head, face, jaw or neck geometry, remember that
  surfaces can identify a person (ADR-0006).
- **Don't share secrets.** Passwords, keys and tokens stay out of the repository and
  out of the conversation; use `~/.pgpass`, SSH keys and environment variables.

### With a chatbot (no access to your files)

A chatbot can still help: paste a config section, a step function or an error message
and ask what it means or how to change it. Paste only what is needed, nothing private,
and check its suggestions with a dry run or the tests before relying on them. The
pages of this documentation (for example [](concepts.md)) are good context to paste
first.

## Mixing the two

A common pattern: you set up the study and write the model by hand; an assistant wires
in a new tool, runs the convergence study overnight and summarises it; you review the
result in the dashboard and commit; the record run is started by whoever is at the
keyboard. The recorded provenance is the same either way - it describes what ran, not
who typed it.
