"""Analytics tables: Parquet + Delta Lake via polars (delta-rs under the hood).

Pattern: each simulation post-processing activity produces a small polars
DataFrame of scalar/tabular results. `append_results` stamps every row with
lineage columns and appends to a Delta table. Analyses then read a *specific
table version* and record that snapshot as an input artifact, so a figure in
a paper is traceable to exact rows -> exact runs -> exact images.

Requires the `tables` extra: polars + deltalake.
"""

from __future__ import annotations

from uuid import UUID

import polars as pl

from ..models import TableMeta

LINEAGE_COLUMNS = ("_activity_id", "_artifact_id", "_subject_id")


def append_results(
    df: pl.DataFrame,
    table_uri: str,
    *,
    activity_id: UUID,
    artifact_id: UUID | None = None,
    subject_id: UUID | None = None,
    storage_options: dict[str, str] | None = None,
) -> int:
    """Append rows with lineage columns; return the new Delta table version."""
    from deltalake import DeltaTable

    stamped = df.with_columns(
        pl.lit(str(activity_id)).alias("_activity_id"),
        pl.lit(str(artifact_id) if artifact_id else None, dtype=pl.String).alias("_artifact_id"),
        pl.lit(str(subject_id) if subject_id else None, dtype=pl.String).alias("_subject_id"),
    )
    stamped.write_delta(table_uri, mode="append", storage_options=storage_options)
    return DeltaTable(table_uri, storage_options=storage_options).version()


def snapshot(
    table_uri: str, version: int | None = None, storage_options: dict[str, str] | None = None
) -> tuple[pl.DataFrame, TableMeta]:
    """Read a pinned version of a Delta table and describe it for provenance."""
    from deltalake import DeltaTable

    dt = DeltaTable(table_uri, version=version, storage_options=storage_options)
    df = pl.read_delta(table_uri, version=dt.version(), storage_options=storage_options)
    meta = TableMeta(
        n_rows=df.height,
        columns={k: str(v) for k, v in df.schema.items()},
        delta_table_uri=table_uri,
        delta_version=dt.version(),
    )
    return df, meta
