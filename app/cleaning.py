from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO, StringIO
from typing import Any

import pandas as pd


@dataclass
class CleaningReport:
    rows_in: int
    rows_out: int
    empty_rows_removed: int
    duplicate_rows_removed: int
    columns: list[str]


def read_csv_bytes(raw: bytes) -> pd.DataFrame:
    decoded = raw.decode("utf-8-sig", errors="replace")
    return pd.read_csv(StringIO(decoded))


def read_excel_bytes(raw: bytes) -> pd.DataFrame:
    return pd.read_excel(BytesIO(raw))


def read_tabular_bytes(raw: bytes, filename: str) -> pd.DataFrame:
    lowered = (filename or "").lower()
    if lowered.endswith(".csv"):
        return read_csv_bytes(raw)
    if lowered.endswith(".xlsx") or lowered.endswith(".xls"):
        return read_excel_bytes(raw)
    raise ValueError("Unsupported file type. Use CSV or Excel (.xlsx/.xls).")


def clean_dataframe(df: pd.DataFrame) -> tuple[pd.DataFrame, CleaningReport]:
    rows_in = len(df.index)

    normalized_columns = [str(c).strip() for c in df.columns.tolist()]
    df = df.copy()
    df.columns = normalized_columns

    df = df.dropna(how="all")
    after_empty_drop = len(df.index)

    df = df.drop_duplicates()
    rows_out = len(df.index)

    report = CleaningReport(
        rows_in=rows_in,
        rows_out=rows_out,
        empty_rows_removed=rows_in - after_empty_drop,
        duplicate_rows_removed=after_empty_drop - rows_out,
        columns=normalized_columns,
    )
    return df, report


def preview_rows(df: pd.DataFrame, max_rows: int = 10) -> list[dict[str, Any]]:
    return df.head(max_rows).to_dict(orient="records")
