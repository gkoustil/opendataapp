from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from .ckan import build_ckan_client
from .cleaning import clean_dataframe, preview_rows, read_tabular_bytes

# Always load .env from project root (opendataapp/.env), regardless of launch directory.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")

app = FastAPI(title="opendataapp", version="0.1.0")


def _tmp_dir() -> Path:
    path = Path(os.getenv("APP_TMP_DIR", "tmp"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _ui_file() -> Path:
    return Path("ui") / "index.html"


def _require_supported_file(filename: str) -> None:
    lowered = filename.lower()
    if not (lowered.endswith(".csv") or lowered.endswith(".xlsx") or lowered.endswith(".xls")):
        raise HTTPException(
            status_code=400,
            detail="Only CSV or Excel (.xlsx/.xls) upload is supported.",
        )


def _split_csv_values(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", response_class=FileResponse)
def ui() -> FileResponse:
    file_path = _ui_file()
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="UI file not found.")
    return FileResponse(path=file_path)


@app.post("/validate-file")
async def validate_file(file: UploadFile = File(...)) -> dict:
    _require_supported_file(file.filename or "")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    try:
        df = read_tabular_bytes(raw, file.filename or "")
        cleaned_df, report = clean_dataframe(df)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"File parsing failed: {exc}") from exc

    return {
        "source_filename": file.filename,
        "output_format": "CSV",
        "report": {
            "rows_in": report.rows_in,
            "rows_out": report.rows_out,
            "empty_rows_removed": report.empty_rows_removed,
            "duplicate_rows_removed": report.duplicate_rows_removed,
            "columns": report.columns,
        },
        "preview": preview_rows(cleaned_df, max_rows=10),
    }


@app.post("/publish-file")
async def publish_file(
    file: UploadFile = File(...),
    dataset_slug: str = Form(...),
    dataset_title: str = Form(...),
    owner_org: str = Form(...),
    dataset_notes: str = Form("Uploaded from opendataapp"),
    license_id: str = Form("cc-by"),
    resource_name: str = Form("uploaded-csv"),
    resource_format: str = Form("CSV"),
    private: bool = Form(False),
    title_el: str = Form(""),
    title_en: str = Form(""),
    notes_el: str = Form(""),
    notes_en: str = Form(""),
    tag_string: str = Form(""),
    theme_csv: str = Form(""),
    access_rights: str = Form(""),
    frequency: str = Form(""),
    dcat_type_csv: str = Form(""),
    language_options_csv: str = Form(""),
    hvd_category_csv: str = Form(""),
    applicable_legislation_csv: str = Form(""),
    contact_name: str = Form(""),
    contact_email: str = Form(""),
    contact_uri: str = Form(""),
    contact_url: str = Form(""),
    publisher_name: str = Form(""),
    publisher_email: str = Form(""),
    publisher_uri: str = Form(""),
    publisher_url: str = Form(""),
    publisher_identifier: str = Form(""),
    publisher_type: str = Form(""),
) -> dict:
    _require_supported_file(file.filename or "")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    try:
        df = read_tabular_bytes(raw, file.filename or "")
        cleaned_df, report = clean_dataframe(df)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"File parsing failed: {exc}") from exc

    temp_csv = _tmp_dir() / f"cleaned_{uuid.uuid4().hex}.csv"
    cleaned_df.to_csv(temp_csv, index=False, encoding="utf-8")

    extra_fields: dict[str, Any] = {}
    tags_list = _split_csv_values(tag_string)
    if tags_list:
        extra_fields["tag_string"] = ", ".join(tags_list)
    if theme_csv.strip():
        extra_fields["theme"] = _split_csv_values(theme_csv)
    if access_rights.strip():
        extra_fields["access_rights"] = access_rights.strip()
    if frequency.strip():
        extra_fields["frequency"] = frequency.strip()
    if dcat_type_csv.strip():
        extra_fields["dcat_type"] = _split_csv_values(dcat_type_csv)
    if language_options_csv.strip():
        extra_fields["language_options"] = _split_csv_values(language_options_csv)
    if hvd_category_csv.strip():
        extra_fields["hvd_category"] = _split_csv_values(hvd_category_csv)
    if applicable_legislation_csv.strip():
        extra_fields["applicable_legislation"] = _split_csv_values(applicable_legislation_csv)

    translated_title = {"el": title_el.strip(), "en": title_en.strip()}
    translated_notes = {"el": notes_el.strip(), "en": notes_en.strip()}
    if translated_title["el"] or translated_title["en"]:
        extra_fields["title_translated"] = translated_title
    if translated_notes["el"] or translated_notes["en"]:
        extra_fields["notes_translated"] = translated_notes
    if translated_title["el"] and not dataset_title.strip():
        dataset_title = translated_title["el"]
    if translated_notes["el"] and not dataset_notes.strip():
        dataset_notes = translated_notes["el"]

    contact_item = {
        "name": contact_name.strip(),
        "email": contact_email.strip(),
        "uri": contact_uri.strip(),
        "url": contact_url.strip(),
    }
    if any(contact_item.values()):
        extra_fields["contact"] = [contact_item]

    publisher_item = {
        "name": publisher_name.strip(),
        "email": publisher_email.strip(),
        "uri": publisher_uri.strip(),
        "url": publisher_url.strip(),
        "identifier": publisher_identifier.strip(),
        "type": publisher_type.strip(),
    }
    if any(publisher_item.values()):
        extra_fields["publisher"] = [publisher_item]

    try:
        client = build_ckan_client()
        dataset = client.package_create(
            name=dataset_slug,
            title=dataset_title,
            owner_org=owner_org,
            notes=dataset_notes,
            license_id=license_id,
            private=private,
            extra_fields=extra_fields,
        )
        resource = client.resource_create(
            package_id=dataset["id"],
            resource_name=resource_name,
            resource_format=resource_format,
            upload_path=temp_csv,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        if temp_csv.exists():
            temp_csv.unlink()

    return {
        "source_filename": file.filename,
        "output_format": "CSV",
        "dataset": {
            "id": dataset.get("id"),
            "name": dataset.get("name"),
            "title": dataset.get("title"),
        },
        "resource": {
            "id": resource.get("id"),
            "name": resource.get("name"),
            "format": resource.get("format"),
            "url": resource.get("url"),
        },
        "cleaning_report": {
            "rows_in": report.rows_in,
            "rows_out": report.rows_out,
            "empty_rows_removed": report.empty_rows_removed,
            "duplicate_rows_removed": report.duplicate_rows_removed,
            "columns": report.columns,
        },
    }
