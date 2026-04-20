from __future__ import annotations

import os
import uuid
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from .ckan import build_ckan_client
from .cleaning import clean_dataframe, preview_rows, read_tabular_bytes

# Always load .env from project root (opendataapp/.env), regardless of launch directory.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env", override=True)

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


def _clean_to_temp_csv(file_name: str, raw: bytes) -> tuple[Path, dict]:
    try:
        df = read_tabular_bytes(raw, file_name)
        cleaned_df, report = clean_dataframe(df)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"File parsing failed: {exc}") from exc

    temp_csv = _tmp_dir() / f"cleaned_{uuid.uuid4().hex}.csv"
    cleaned_df.to_csv(temp_csv, index=False, encoding="utf-8")
    report_payload = {
        "rows_in": report.rows_in,
        "rows_out": report.rows_out,
        "empty_rows_removed": report.empty_rows_removed,
        "duplicate_rows_removed": report.duplicate_rows_removed,
        "columns": report.columns,
    }
    return temp_csv, report_payload


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/debug/ckan-auth")
def debug_ckan_auth() -> dict:
    base_url = os.getenv("CKAN_BASE_URL", "")
    token = os.getenv("CKAN_API_TOKEN", "")
    auth_mode = os.getenv("CKAN_AUTH_MODE", "authorization_raw").strip().lower()
    masked = ""
    if token:
        if len(token) <= 10:
            masked = token[0:2] + "***"
        else:
            masked = token[:6] + "..." + token[-6:]

    try:
        client = build_ckan_client()
        me_info = None
        me_error = None
        try:
            me = client.user_show_me()
            me_info = {
                "id": me.get("id"),
                "name": me.get("name"),
                "email": me.get("email"),
            }
        except Exception as exc:  # noqa: BLE001
            me_error = str(exc)

        orgs_error = None
        orgs = []
        try:
            orgs = client.organization_list_for_user(permission="create_dataset")
        except Exception as exc:  # noqa: BLE001
            orgs_error = str(exc)

        return {
            "base_url": base_url,
            "auth_mode": auth_mode,
            "token_fingerprint": masked,
            "user": me_info,
            "user_check_error": me_error,
            "create_dataset_orgs": [
                {"id": org.get("id"), "name": org.get("name"), "title": org.get("title")}
                for org in orgs
            ],
            "org_check_error": orgs_error,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "base_url": base_url,
            "auth_mode": auth_mode,
            "token_fingerprint": masked,
            "error": str(exc),
        }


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

    df = read_tabular_bytes(raw, file.filename or "")
    cleaned_df, report = clean_dataframe(df)
    report_payload = {
        "rows_in": report.rows_in,
        "rows_out": report.rows_out,
        "empty_rows_removed": report.empty_rows_removed,
        "duplicate_rows_removed": report.duplicate_rows_removed,
        "columns": report.columns,
    }

    return {
        "source_filename": file.filename,
        "output_format": "CSV",
        "report": report_payload,
        "preview": preview_rows(cleaned_df, max_rows=10),
    }


@app.post("/create-package-upload")
async def create_package_upload(
    file: UploadFile = File(...),
    dataset_slug: str = Form(...),
    owner_org: str = Form(...),
    title_el: str = Form(...),
    notes_el: str = Form(...),
    resource_name: str = Form(...),
    title_en: str = Form(""),
    notes_en: str = Form(""),
    license_id: str = Form("cc-by"),
    private: bool = Form(False),
) -> dict:
    if not dataset_slug.strip() or not owner_org.strip():
        raise HTTPException(status_code=400, detail="dataset_slug and owner_org are required.")
    if not title_el.strip() or not notes_el.strip():
        raise HTTPException(status_code=400, detail="title_el and notes_el are required.")

    _require_supported_file(file.filename or "")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    temp_csv, report_payload = _clean_to_temp_csv(file.filename or "", raw)
    translated_title = {"el": title_el.strip(), "en": title_en.strip()}
    translated_notes = {"el": notes_el.strip(), "en": notes_en.strip()}
    extra_fields = {
        "title_translated": translated_title,
        "notes_translated": translated_notes,
    }

    try:
        client = build_ckan_client()
        dataset = client.package_create(
            name=dataset_slug,
            title=title_el.strip(),
            owner_org=owner_org,
            notes=notes_el.strip(),
            license_id=license_id,
            private=private,
            extra_fields=extra_fields,
        )
        resource = client.resource_create(
            package_id=dataset["id"],
            resource_name=resource_name,
            resource_format="CSV",
            upload_path=temp_csv,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        if temp_csv.exists():
            temp_csv.unlink()

    return {
        "workflow": "create_package_upload",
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
        "cleaning_report": report_payload,
    }


@app.post("/update-existing-resource")
async def update_existing_resource(
    file: UploadFile = File(...),
    resource_id: str = Form(...),
    resource_name: str = Form(""),
    resource_format: str = Form("CSV"),
) -> dict:
    if not resource_id.strip():
        raise HTTPException(status_code=400, detail="resource_id is required.")

    _require_supported_file(file.filename or "")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    temp_csv, report_payload = _clean_to_temp_csv(file.filename or "", raw)
    try:
        client = build_ckan_client()
        resource = client.resource_update(
            resource_id=resource_id.strip(),
            upload_path=temp_csv,
            resource_name=resource_name.strip() or None,
            resource_format=resource_format.strip() or None,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        if temp_csv.exists():
            temp_csv.unlink()

    return {
        "workflow": "update_existing_resource",
        "source_filename": file.filename,
        "output_format": "CSV",
        "resource": {
            "id": resource.get("id"),
            "name": resource.get("name"),
            "format": resource.get("format"),
            "url": resource.get("url"),
            "package_id": resource.get("package_id"),
        },
        "cleaning_report": report_payload,
    }
