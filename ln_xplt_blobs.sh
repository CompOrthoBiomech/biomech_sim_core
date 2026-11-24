#!/bin/sh

cd workflows/knee_contact && mkdir -p .biomech_sim/scratch/xplt
for l in h1_4 h1_0 h0_7 h0_5; do
  d=$(jq -r .artifacts.xplt.digest handles/mesh_convergence/knee001/$l/run.json | cut -d: -f2)
  ln -sf "$PWD/.biomech_sim/blobs/sha256/${d:0:2}/${d:2:2}/$d" .biomech_sim/scratch/xplt/knee001_$l.xplt
done
