from __future__ import annotations

import re
import unicodedata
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
    original_columns: list[str]


_GREEK_TO_LATIN = {
    "α": "a",
    "β": "v",
    "γ": "g",
    "δ": "d",
    "ε": "e",
    "ζ": "z",
    "η": "i",
    "θ": "th",
    "ι": "i",
    "κ": "k",
    "λ": "l",
    "μ": "m",
    "ν": "n",
    "ξ": "x",
    "ο": "o",
    "π": "p",
    "ρ": "r",
    "σ": "s",
    "ς": "s",
    "τ": "t",
    "υ": "y",
    "φ": "f",
    "χ": "ch",
    "ψ": "ps",
    "ω": "o",
}


def _transliterate_greek(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    without_diacritics = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    base = without_diacritics.lower()
    return "".join(_GREEK_TO_LATIN.get(ch, ch) for ch in base)


def _sanitize_column_name(raw_name: str, index: int, used: set[str]) -> str:
    transliterated = _transliterate_greek(str(raw_name).strip())
    normalized = re.sub(r"[^a-zA-Z0-9_]+", "_", transliterated)
    normalized = re.sub(r"_+", "_", normalized).strip("_").lower()

    if not normalized:
        normalized = f"col_{index + 1}"
    if not re.match(r"^[a-z_]", normalized):
        normalized = f"col_{normalized}"

    candidate = normalized
    suffix = 2
    while candidate in used:
        candidate = f"{normalized}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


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

    original_columns = [str(c).strip() for c in df.columns.tolist()]
    used: set[str] = set()
    normalized_columns = [
        _sanitize_column_name(c, idx, used) for idx, c in enumerate(original_columns)
    ]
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
        original_columns=original_columns,
    )
    return df, report


def preview_rows(df: pd.DataFrame, max_rows: int = 10) -> list[dict[str, Any]]:
    return df.head(max_rows).to_dict(orient="records")
