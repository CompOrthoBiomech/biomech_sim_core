# ADR-0022: Ingest archived external data losslessly, then discard the local copy

- **Status:** Accepted
- **Date:** 2026-12-08

## Context
knee_contact's segmentation was a copy of kneemesh's `examples/knee.nrrd`. That copy was
made outside our provenance, from Open Knee(s) specimen oks003. The specimen's sources are
archived on SimTK:
- segmentations in the anonymous Subversion repository (`oks/oks003/segmentation`,
  revision 3413);
- the robotic joint-mechanics data as a release package, which needs a login.

The two sources need different handling:
- The segmentations are 92 NIfTI masks, 7.1 GB, all 0/1. Most are int16 on the full
  MRI grid, so almost all of the bytes are empty space. Cropped to the mask and stored
  as uint8 gzip NRRD, the set is under 1 MB.
- The joint-mechanics package is a simVITRO export: TDMS binaries and LabVIEW-style
  `.cfg` text inside zipped `.sVprj` project files.

Validating the model needs the trials' sensor poses and loads, the probed registration
spheres and the anatomical landmarks. The archive's remaining contents are plots,
pre-synchronisation logs and patellofemoral pressure data.

`knee.nrrd` can be rebuilt exactly from nine of the masks. They are the AGS segmenter's
final set, written in label order, with later labels winning where masks overlap: 0
differing voxels.

## Decision
1. **External sources are ingested losslessly into the study's own formats.** Each
   ingest activity records:
   - the source (URL, revision);
   - each raw file's name and SHA-256;
   - one artifact per source file.

   Anyone can re-fetch a raw file and check that an artifact came from it.
2. **Label masks (`steps.ingest.label_masks`):**
   - cropped to their non-zero bounding box (origin moved, so physical positions are
     unchanged), cast to uint8 and written as gzip NRRD;
   - checked first: the crop, put back on the source grid, must equal the source
     voxel for voxel (non-zero to 1);
   - refused if a mask holds anything but 0 and one other value.

   Other files in the folder (e.g. a Slicer scene) are stored unchanged.
3. **Compose the multi-label segmentation from ingested masks (`steps.ingest.compose_segmentation`).**
   - It runs as a recorded activity that uses the masks it reads.
   - The study config names one mask per label; masks are written in label order, and
     later labels win where masks overlap.
   - Output goes on the first mask's grid, cropped to the union of the labels.

   The shared Snakefile takes either form of a subject's `segmentation`: a file, as
   before, or `masks` plus a `compose` map.
4. **A new artifact kind, `experiment`, for measured data** (`ExperimentMeta`):
   - the apparatus, specimen and trial, the loading condition and nominal flexion angle;
   - the channels with their units, and the frame;
   - its content: `time_series` (Parquet, one per trial) or `setup` (JSON: probed
     points, sensor transforms, registration data).

   The simVITRO reader is `biomech_sim_core.io.simvitro`, behind the `experiments`
   extra (nptdms). Sensor poses are metres and radians, with roll/pitch/yaw as extrinsic
   x-y-z rotations. This is the only convention under which the probed sphere points fit
   spheres (radius 10.2-10.8 mm, residual <= 0.8 mm).
5. **Archives that need a login or have formats only one lab uses are also kept whole.**
   The original zip is stored as an `other` artifact and never discarded. Re-extraction
   stays possible if a field we skipped is needed later.
6. **Discarding the local raw copy is a separate, explicit command:**
   `maintenance discard-sources <study> <folder>`. It deletes only files that meet all
   of these conditions:
   - their SHA-256 is recorded by a succeeded ingest activity of a record run (or a
     draft run, with `--allow-drafts`);
   - all of that activity's outputs are live, and their blobs are present.

   It is a dry run unless `--execute`. It is never a side effect of a workflow step: a
   later clean slate deletes blobs, and the source must survive that.

## Consequences
- Studies start from the archived source, not from copies passed between projects.
  knee_contact's lineage now begins at SimTK revision 3413.
- Raw segmentations cost nothing locally after ingest; a re-run needs a re-fetch
  (anonymous, scripted).
- A new artifact kind (`experiment`) means a new `artifact_kind` enum value: models and
  `schema.sql` changed together.
- The mask ingest refuses multi-valued masks. A real multi-label source goes through
  the single-file path (`segmentation: <file>`).

## Alternatives considered
- **Keep the raw files:** 7.1 GB of zeros per specimen; nothing gained over a
  verifiable conversion.
- **Gzip the NIfTI as is:** smaller, but keeps 19 grids and int16. A cropped uint8 NRRD
  is what kneemesh reads anyway.
- **Merge all masks into one label map:** the segmenters' masks overlap, so merging
  would lose information.
- **Store the joint-mechanics trials as plain `table` artifacts:** these are
  measurements in a frame, with units. Validation queries them by condition and angle.
