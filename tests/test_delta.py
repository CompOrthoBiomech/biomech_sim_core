from __future__ import annotations

from uuid import uuid4

import pytest

pl = pytest.importorskip("polars")
pytest.importorskip("deltalake")

from biomech_sim_core.tables.delta import append_results, snapshot


def test_append_and_pinned_snapshot(tmp_path):
    uri = str(tmp_path / "contact_results")
    a1, a2 = uuid4(), uuid4()
    v0 = append_results(
        pl.DataFrame({"t": [0.0, 0.1], "peak_contact_MPa": [1.2, 3.4]}), uri, activity_id=a1
    )
    v1 = append_results(pl.DataFrame({"t": [0.0], "peak_contact_MPa": [2.0]}), uri, activity_id=a2)
    assert (v0, v1) == (0, 1)

    _df_old, meta_old = snapshot(uri, version=0)
    df_new, meta_new = snapshot(uri)
    assert meta_old.n_rows == 2 and meta_new.n_rows == 3
    assert meta_new.delta_version == 1
    assert set(df_new["_activity_id"].unique()) == {str(a1), str(a2)}
