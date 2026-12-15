# The ideas in plain words

You don't need a background in databases or data engineering to use biomech_sim_core.
This page explains the handful of ideas behind it, in the terms of a modelling study.
The rest of the documentation uses these words.

## The problem

A simulation study makes a lot of files: images, segmentations, surfaces, meshes, model
files, results, logs, tables, figures. Months later someone asks *"which mesh, which
material parameters and which version of the code gave the numbers in Table 2?"* With
folders and file names alone, that question is often hard to answer, and a re-run with
a small change quietly overwrites what came before.

biomech_sim_core answers it by keeping, for every file a study makes, a short record of
**how it was made**: from which files, by which step, with which settings and which
software. That record is called **provenance**. It is written automatically while the
study runs; nobody has to remember to update a spreadsheet or run a sync command.

## The words

**Study**
: One research question with its subjects, its settings and its own git repository
  (a folder whose history is tracked by git). A template sets one up for you.

**Step** (or *activity*)
: One stage of the work: importing a segmentation, building a mesh, writing a model,
  running a solver, extracting results. A step can run any tool you like; see
  [](your-tools.md).

**Artifact**
: A file a step used or made, plus a description of it: what kind of thing it is
  (an image, a mesh, a model, a result, a table, a log ...), its units and
  coordinate frame where that matters, and which step made it. Artifacts never change;
  a re-run that makes something different makes a *new* artifact, so earlier results
  stay available.

**Workflow**
: The chain of steps, written down once so that a computer can run it - on a laptop,
  on a cluster, or with the heavy solves on another machine. We use
  [Snakemake](https://snakemake.readthedocs.io), a widely used tool for this; it only
  decides what to run and when. The steps themselves are ordinary Python functions.

**Blob store**
: The folder where the files' contents are kept. Each file is stored under a name
  computed from its contents (a fingerprint, or *hash*), so an identical file is stored
  once, and a changed file can never silently replace an old one.

**Spool**
: A folder of small text files (JSON) holding the provenance records, written as the
  study runs. This is all a study needs: no server, no database.

**Catalog**
: All the records together, so you can search across studies: *"every mesh made with
  this setting"*, *"everything that came from subject 3"*. It can be read straight from
  the spools, or loaded into a database (PostgreSQL) when a group wants one shared,
  always-on catalog. You never have to write database queries; the dashboard and Python
  functions do that.

**Results table**
: The numbers a study reports (peak pressures, contact areas, forces ...) collected in
  one table, each row pointing back to the simulation it came from. Easy to load in
  Python (polars, pandas) for plots and statistics.

**Draft and record runs**
: A *draft* is a try-out: uncommitted code, a local change, an exploratory setting.
  A *record* run starts from committed code only, so its results can be traced to exact
  versions. Only record results are meant to be published or cited.

**Release**
: A frozen, named set of results (and everything they came from) that you publish or
  share - for a paper, say. Releases can be signed, so others can check nothing changed.

## What you do, and what it does

You write down your study: its subjects, its settings, and the model itself. You run
the workflow. biomech_sim_core then

- stores every file once, by content, and never overwrites it;
- records how each one was made;
- tells you whether a result came from committed code (*record*) or a try-out (*draft*);
- lets you browse it all - files, how they relate, 3-D results - in a dashboard;
- cleans up superseded try-outs safely, without losing anything a result depends on.

Next: [](getting-started.md), then the [walkthrough](walkthrough/index.md), a real
study from start to finish.
