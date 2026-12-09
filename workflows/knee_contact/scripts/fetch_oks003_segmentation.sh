#!/bin/bash
# Fetch Open Knee(s) oks003's segmentations from SimTK's Subversion repository
# (anonymous; ~7 GB of uncompressed NIfTI masks) into data/knee001/simtk_segmentation.
# The ingest (Snakefile: ingest_segmentation) records each file's SHA-256, so a copy
# fetched later can be checked against the record run's.
set -euo pipefail
cd "$(dirname "$0")/.."
REV=${REV:-3413}
BASE=https://simtk.org/svn/openknee/oks/oks003/segmentation
DEST=data/knee001/simtk_segmentation
mkdir -p "$DEST"
files=$(curl -sfL "$BASE/?p=$REV" | grep -o 'href="[^"/]*?p=[0-9]*"' | sed 's/href="//;s/?p=[0-9]*"$//')
for f in $files; do
  [ -s "$DEST/$f" ] && continue
  curl -sfL --retry 3 "$BASE/$f?p=$REV" -o "$DEST/$f.part" && mv "$DEST/$f.part" "$DEST/$f"
  echo "$f"
done
