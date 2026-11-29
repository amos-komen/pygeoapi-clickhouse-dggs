import re
from pathlib import Path
from typing import Dict, List

import clickhouse_connect
import numpy as np
import pandas as pd

HOST = "localhost"
PORT = 8123
USERNAME = "default"
PASSWORD = ""
DATABASE = "dggs_project"

DATASETS: Dict[str, Dict[str, str]] = {
    "traps": {
        "file": "traps.csv",
        "order_by": "(rhealpix, trap_id)",
    },
    "stoat_cover": {
        "file": "stoat_cover.csv",
        "order_by": "(resolution, rhealpix, trap_id)",
    },
    "ferret_cover": {
        "file": "ferret_cover.csv",
        "order_by": "(resolution, rhealpix, trap_id)",
    },
    "basic_ecosystems": {
        "file": "basic_ecosystems.csv",
        "order_by": "(resolution, rhealpix, ecosystem)",
    },
    "pasture_buffer_1500m": {
        "file": "pasture+1.5km_buffer.csv",
        "order_by": "(resolution, rhealpix)",
    },
}


def clean_col_name(col: str) -> str:
    """Convert raw CSV column names to clean snake_case identifiers."""
    cleaned = re.sub(r"[^0-9a-zA-Z]+", "_", col.strip().lower())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned or "col"


def infer_clickhouse_type(series: pd.Series) -> str:
    """Map a pandas Series to a safe ClickHouse column type."""
    non_null = series.dropna()
    has_nulls = series.isna().any()

    if len(non_null) == 0:
        return "Nullable(String)"

    if pd.api.types.is_integer_dtype(series.dtype):
        base = "Int64"
    elif pd.api.types.is_float_dtype(series.dtype):
        # Check if all non-null values are whole numbers for nullable integer-like fields
        if has_nulls and np.all(np.equal(np.mod(non_null, 1), 0)):
            base = "Int64"
        else:
            base = "Float64"
    elif pd.api.types.is_bool_dtype(series.dtype):
        base = "UInt8"
    else:
        base = "String"

    return f"Nullable({base})" if has_nulls else base


def prepare_dataframe(df: pd.DataFrame) -> tuple[pd.DataFrame, List[str]]:
    """Normalize column names and convert NaN/NaT to None for ClickHouse insertion."""
    df = df.copy()

    # Deduplicate column names if normalization produces collisions
    seen: Dict[str, int] = {}
    new_cols: List[str] = []
    for raw_col in df.columns:
        base = clean_col_name(raw_col)
        count = seen.get(base, 0)
        seen[base] = count + 1
        new_cols.append(f"{base}_{count + 1}" if count > 0 else base)

    df.columns = new_cols

    # Cast int-like nullable float columns to Int64 where appropriate
    col_defs: List[str] = []
    for col in df.columns:
        series = df[col]
        non_null = series.dropna()
        has_nulls = series.isna().any()

        if pd.api.types.is_float_dtype(series.dtype) and has_nulls and len(non_null) > 0:
            if np.all(np.equal(np.mod(non_null, 1), 0)):
                df[col] = series.astype("Int64")

        ch_type = infer_clickhouse_type(df[col])
        col_defs.append(f"`{col}` {ch_type}")

        # Convert string columns cleanly and replace pandas/numpy NAs with Python None
        if ch_type.endswith("String)") or ch_type == "String":
            df[col] = df[col].where(df[col].notna(), None)
            df[col] = df[col].apply(lambda v: str(v) if v is not None else None)
        else:
            df[col] = df[col].astype(object).where(df[col].notna(), None)

    return df, col_defs


def ingest_all(data_dir: Path = Path(".")) -> None:
    client = clickhouse_connect.get_client(
        host=HOST,
        port=PORT,
        username=USERNAME,
        password=PASSWORD,
    )
    safe_db = DATABASE.replace("`", "``")
    client.command(f"CREATE DATABASE IF NOT EXISTS `{safe_db}`")

    for table_name, cfg in DATASETS.items():
        csv_path = data_dir / cfg["file"]
        if not csv_path.exists():
            print(f"[SKIP] {csv_path} not found.")
            continue

        raw_df = pd.read_csv(csv_path)
        clean_df, col_defs = prepare_dataframe(raw_df)

        safe_tbl = table_name.replace("`", "``")
        create_sql = f"""
        CREATE TABLE IF NOT EXISTS `{safe_db}`.`{safe_tbl}` (
            {", ".join(col_defs)}
        )
        ENGINE = MergeTree()
        ORDER BY {cfg["order_by"]}
        """
        client.command(create_sql)
        client.command(f"TRUNCATE TABLE IF EXISTS `{safe_db}`.`{safe_tbl}`")

        client.insert_df(f"`{safe_db}`.`{safe_tbl}`", clean_df)
        count = client.command(f"SELECT count() FROM `{safe_db}`.`{safe_tbl}`")
        print(f"[OK] {safe_db}.{safe_tbl} <- {csv_path.name} ({count} rows)")


if __name__ == "__main__":
    ingest_all()
