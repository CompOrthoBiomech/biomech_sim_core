"""Study dashboard (ADR-0013, ADR-0014), a trame app. Requires the `dashboard` extra.

* `app` - the dashboard: fuzzy search, study tree, artifact details and lineage, and
  previews (`biomech-sim-dashboard <study roots>`);
* `result_panel` - the 3-D FEBio result panel, placed into any trame layout;
* `viewer` - one study's results around the panel (`biomech-sim-viewer <study root>`);
* `pipeline` - the panel's VTK side, usable without a browser (tests, screenshots);
* `results` - local mode data: study spools, handles and blob stores.
"""
