"""Generic, tracked workflow steps shared by every study.

Each step opens one tracked activity, reads its inputs from handle files, and
writes one handle file. Study Snakefiles call them from thin rules; they can also
be called directly (tests, notebooks). Only the FE model itself is study code:
it is passed to `febio.build_model` as a `build` callable.

Modules import heavy dependencies at module level, so import only what you use:
  ingest       - extras [imaging]
  geometry     - extras [kneemesh]
  febio        - extras [febio]
  qoi          - extras [tables, febio]
  verification - extras [tables, febio]
"""
