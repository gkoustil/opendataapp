from __future__ import annotations

import os
import uuid
from io import BytesIO
from pathlib import Path
import logging
from urllib.parse import quote, urlencode

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
import pandas as pd
from starlette.middleware.sessions import SessionMiddleware

from .db import get_app_user_by_username, get_workflow_file, init_db, list_sent_datasets, save_workflow_log
from .ckan import build_ckan_client
from .cleaning import clean_dataframe, preview_rows, read_tabular_bytes
from .forms import CreatePackageUploadForm, get_license_options
from .license_detection import detect_license_from_upload
from .models import WorkflowLog
from .security import verify_password
from .schemas import (
    AddResourceToPackageResponse,
    CreatePackageUploadResponse,
    DebugCkanAuthResponse,
    HealthResponse,
    LicenseOptionsResponse,
    UpdateExistingResourceResponse,
    ValidateFileResponse,
)

# Always load .env from project root (opendataapp/.env), regardless of launch directory.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env", override=True)

app = FastAPI(title="opendataapp", version="0.1.0")
logger = logging.getLogger(__name__)
templates = Jinja2Templates(directory="ui")
app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("APP_SESSION_SECRET", "dev-only-change-me"),
    same_site="lax",
)


@app.on_event("startup")
def startup_event() -> None:
    init_db()


def _tmp_dir() -> Path:
    path = Path(os.getenv("APP_TMP_DIR", "tmp"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _require_supported_file(filename: str) -> None:
    lowered = filename.lower()
    if not (lowered.endswith(".csv") or lowered.endswith(".xlsx") or lowered.endswith(".xls")):
        raise HTTPException(
            status_code=400,
            detail="Only CSV or Excel (.xlsx/.xls) upload is supported.",
        )


def _ensure_single_sheet_excel(filename: str, raw: bytes) -> None:
    lowered = (filename or "").lower()
    if not (lowered.endswith(".xlsx") or lowered.endswith(".xls")):
        return

    try:
        with pd.ExcelFile(BytesIO(raw)) as workbook:
            sheet_names = workbook.sheet_names
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"File parsing failed: {exc}") from exc

    if len(sheet_names) > 1:
        sheet_list = ", ".join(sheet_names)
        raise HTTPException(
            status_code=400,
            detail=(
                "Το αρχείο Excel πρέπει να περιέχει ακριβώς ένα φύλλο για μεταφόρτωση στο Data.gov. "
                f"Βρέθηκαν {len(sheet_names)} φύλλα: {sheet_list}"
            ),
        )


def _clean_to_temp_csv(file_name: str, raw: bytes) -> tuple[Path, dict]:
    try:
        _ensure_single_sheet_excel(file_name, raw)
        df = read_tabular_bytes(raw, file_name)
        cleaned_df, report = clean_dataframe(df)
    except HTTPException:
        raise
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
        "original_columns": report.original_columns,
    }
    return temp_csv, report_payload


def _build_resource_name(resource_name: str, dataset_slug: str) -> str:
    normalized = resource_name.strip()
    if normalized:
        return normalized
    return f"{dataset_slug}.csv"


def _resource_name_from_filename(filename: str, fallback: str) -> str:
    stem = Path(filename or "").stem.strip()
    return stem or fallback


def _is_authenticated(request: Request) -> bool:
    username = request.session.get("username")
    return isinstance(username, str) and bool(username.strip())


def _require_auth_page(request: Request) -> RedirectResponse | None:
    if _is_authenticated(request):
        return None
    return RedirectResponse(url="/login", status_code=303)


def _require_auth_api(request: Request) -> None:
    if not _is_authenticated(request):
        raise HTTPException(status_code=401, detail="Authentication required.")


@app.get("/health")
def health() -> HealthResponse:
    return {"status": "ok"}


@app.get("/license-options", response_model=LicenseOptionsResponse)
def license_options() -> LicenseOptionsResponse:
    options = get_license_options()
    return {
        "count": len(options),
        "options": options,
    }


@app.get("/debug/ckan-auth", response_model=DebugCkanAuthResponse)
def debug_ckan_auth(_: None = Depends(_require_auth_api)) -> DebugCkanAuthResponse:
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


@app.get("/", response_class=HTMLResponse)
def ui(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="index.html",
    )


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request) -> HTMLResponse:
    if _is_authenticated(request):
        return RedirectResponse(url="/datasets", status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"error": ""},
    )


@app.post("/login", response_class=HTMLResponse)
def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
) -> HTMLResponse:
    user = get_app_user_by_username(username.strip())
    if not user or not bool(user.get("is_active")):
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Μη έγκυρα στοιχεία σύνδεσης."},
            status_code=401,
        )

    stored_hash = str(user.get("password_hash") or "")
    if not verify_password(password, stored_hash):
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Μη έγκυρα στοιχεία σύνδεσης."},
            status_code=401,
        )

    request.session["username"] = str(user.get("username"))
    request.session["is_superadmin"] = bool(user.get("is_superadmin"))
    return RedirectResponse(url="/datasets", status_code=303)


@app.get("/logout")
def logout(request: Request) -> RedirectResponse:
    request.session.clear()
    return RedirectResponse(url="/login", status_code=303)


@app.get("/datasets", response_class=HTMLResponse)
def datasets_form_page(request: Request) -> HTMLResponse:
    redirect = _require_auth_page(request)
    if redirect:
        return redirect
    return templates.TemplateResponse(
        request=request,
        name="datasets.html",
    )


@app.get("/datasets-history", response_class=HTMLResponse)
def datasets_page(request: Request) -> HTMLResponse:
    redirect = _require_auth_page(request)
    if redirect:
        return redirect
    base_url = os.getenv("CKAN_BASE_URL", "").rstrip("/")
    entries = list_sent_datasets(limit=1000)
    enriched = []
    for item in entries:
        slug = str(item.get("dataset_slug") or "").strip()
        dataset_url = f"{base_url}/dataset/{slug}" if base_url and slug else None
        params: dict[str, str] = {}
        if slug:
            params["workflow_mode"] = "create"
            params["dataset_slug"] = slug
        dataset_title = str(item.get("dataset_title") or "").strip()
        if dataset_title:
            params["title_el"] = dataset_title
        owner_org = str(item.get("owner_org") or "").strip()
        if owner_org:
            params["owner_org"] = owner_org
        datasets_url = f"/datasets?{urlencode(params)}" if params else "/datasets"

        edit_params: dict[str, str] = {"workflow_mode": "update", "lock_mode": "1"}
        package_id = str(item.get("package_id") or "").strip()
        if package_id:
            edit_params["package_id"] = package_id
            edit_params["lock_package_id"] = "1"
        resource_id = str(item.get("resource_id") or "").strip()
        if resource_id:
            edit_params["resource_id"] = resource_id
        resource_name = str(item.get("resource_name") or "").strip()
        if resource_name:
            edit_params["resource_name_update"] = resource_name
        index_url = f"/datasets?{urlencode(edit_params)}"
        add_params: dict[str, str] = {"workflow_mode": "add"}
        if package_id:
            add_params["package_id"] = package_id
            add_params["lock_package_id"] = "1"
        add_url = f"/datasets?{urlencode(add_params)}"

        log_id = item.get("id")
        file_url = f"/datasets/file/{log_id}" if log_id is not None else None
        enriched.append(
            {
                **item,
                "dataset_url": dataset_url,
                "index_url": index_url,
                "add_url": add_url,
                "datasets_url": datasets_url,
                "file_url": file_url,
            }
        )
    return templates.TemplateResponse(
        request=request,
        name="datasets_history.html",
        context={"datasets": enriched},
    )


@app.get("/datasets/file/{log_id}")
def download_dataset_file(log_id: int, request: Request) -> Response:
    redirect = _require_auth_page(request)
    if redirect:
        return redirect
    row = get_workflow_file(log_id)
    if not row:
        raise HTTPException(status_code=404, detail="File log entry not found.")

    filename = str(row.get("source_filename") or f"dataset-upload-{log_id}.bin")
    content_type = str(row.get("source_content_type") or "application/octet-stream")
    file_blob = row.get("source_file_blob")
    if not isinstance(file_blob, (bytes, bytearray)):
        raise HTTPException(status_code=404, detail="File content not available.")

    filename_safe = filename.replace('"', "")
    filename_encoded = quote(filename_safe)
    headers = {
        "Content-Disposition": f"attachment; filename=\"{filename_safe}\"; filename*=UTF-8''{filename_encoded}",
    }
    return Response(content=bytes(file_blob), media_type=content_type, headers=headers)


@app.post("/validate-file", response_model=ValidateFileResponse)
async def validate_file(
    file: UploadFile = File(...),
    _: None = Depends(_require_auth_api),
) -> ValidateFileResponse:
    _require_supported_file(file.filename or "")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    _ensure_single_sheet_excel(file.filename or "", raw)
    df = read_tabular_bytes(raw, file.filename or "")
    cleaned_df, report = clean_dataframe(df)
    report_payload = {
        "rows_in": report.rows_in,
        "rows_out": report.rows_out,
        "empty_rows_removed": report.empty_rows_removed,
        "duplicate_rows_removed": report.duplicate_rows_removed,
        "columns": report.columns,
        "original_columns": report.original_columns,
    }
    license_detection = detect_license_from_upload(raw, file.filename or "")

    result = {
        "source_filename": file.filename,
        "output_format": "CSV",
        "report": report_payload,
        "preview": preview_rows(cleaned_df, max_rows=10),
        "license_detection": license_detection,
    }
    try:
        save_workflow_log(
            WorkflowLog(
                workflow="validate_file",
                source_filename=file.filename,
                source_content_type=file.content_type,
                source_size_bytes=len(raw),
                source_file_blob=raw,
                output_format="CSV",
                cleaning_report=report_payload,
                response_payload=result,
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Failed to persist validate_file log: %s", exc)
    return result


@app.post("/create-package-upload", response_model=CreatePackageUploadResponse)
async def create_package_upload(
    file: UploadFile = File(...),
    form_data: CreatePackageUploadForm = Depends(CreatePackageUploadForm.as_form),
    _: None = Depends(_require_auth_api),
) -> CreatePackageUploadResponse:
    if not form_data.dataset_slug or not form_data.owner_org:
        raise HTTPException(status_code=400, detail="dataset_slug and owner_org are required.")
    if not form_data.title_el or not form_data.notes_el:
        raise HTTPException(status_code=400, detail="title_el and notes_el are required.")

    _require_supported_file(file.filename or "")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    temp_csv, report_payload = _clean_to_temp_csv(file.filename or "", raw)
    resolved_resource_name = _build_resource_name(
        resource_name=form_data.resource_name,
        dataset_slug=form_data.dataset_slug,
    )
    translated_title = {"el": form_data.title_el, "en": form_data.title_en}
    translated_notes = {"el": form_data.notes_el, "en": form_data.notes_en}
    extra_fields = {
        "title_translated": translated_title,
        "notes_translated": translated_notes,
    }
    if form_data.applicable_legislation:
        extra_fields["applicable_legislation"] = [form_data.applicable_legislation]
    if form_data.dataset_type:
        extra_fields["dataset_type"] = form_data.dataset_type
    if form_data.service_unit:
        extra_fields["publisher"] = [
            {
                "name": form_data.service_unit,
            }
        ]

    try:
        client = build_ckan_client()
        dataset = client.package_create(
            name=form_data.dataset_slug,
            title=form_data.title_el,
            owner_org=form_data.owner_org,
            notes=form_data.notes_el,
            license_id=form_data.license_id,
            private=form_data.private,
            extra_fields=extra_fields,
        )
        resource = client.resource_create(
            package_id=dataset["id"],
            resource_name=resolved_resource_name,
            resource_format="CSV",
            upload_path=temp_csv,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        if temp_csv.exists():
            temp_csv.unlink()

    result = {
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
            "package_id": resource.get("package_id") or dataset.get("id"),
        },
        "cleaning_report": report_payload,
    }
    try:
        save_workflow_log(
            WorkflowLog(
                workflow="create_package_upload",
                source_filename=file.filename,
                source_content_type=file.content_type,
                source_size_bytes=len(raw),
                source_file_blob=raw,
                output_format="CSV",
                dataset_slug=form_data.dataset_slug,
                owner_org=form_data.owner_org,
                applicable_legislation=form_data.applicable_legislation,
                title_el=form_data.title_el,
                title_en=form_data.title_en,
                notes_el=form_data.notes_el,
                notes_en=form_data.notes_en,
                dataset_type=form_data.dataset_type or None,
                license_id=form_data.license_id,
                package_id=dataset.get("id"),
                resource_id=resource.get("id"),
                resource_name=resolved_resource_name,
                cleaning_report=report_payload,
                response_payload=result,
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Failed to persist create_package_upload log: %s", exc)
    return result


@app.post("/add-resource-to-package", response_model=AddResourceToPackageResponse)
async def add_resource_to_package(
    file: UploadFile = File(...),
    package_id: str = Form(...),
    resource_name: str = Form(""),
    resource_format: str = Form("CSV"),
    _: None = Depends(_require_auth_api),
) -> AddResourceToPackageResponse:
    if not package_id.strip():
        raise HTTPException(status_code=400, detail="package_id is required.")

    _require_supported_file(file.filename or "")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    temp_csv, report_payload = _clean_to_temp_csv(file.filename or "", raw)
    resolved_resource_name = resource_name.strip() or _resource_name_from_filename(
        file.filename or "",
        "uploaded-resource",
    )
    try:
        client = build_ckan_client()
        resource = client.resource_create(
            package_id=package_id.strip(),
            resource_name=resolved_resource_name,
            resource_format=resource_format.strip() or "CSV",
            upload_path=temp_csv,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        if temp_csv.exists():
            temp_csv.unlink()

    result = {
        "workflow": "add_resource_to_package",
        "source_filename": file.filename,
        "output_format": "CSV",
        "resource": {
            "id": resource.get("id"),
            "name": resource.get("name"),
            "format": resource.get("format"),
            "url": resource.get("url"),
        },
        "cleaning_report": report_payload,
    }
    try:
        save_workflow_log(
            WorkflowLog(
                workflow="add_resource_to_package",
                source_filename=file.filename,
                source_content_type=file.content_type,
                source_size_bytes=len(raw),
                source_file_blob=raw,
                output_format="CSV",
                package_id=package_id.strip(),
                resource_id=resource.get("id"),
                resource_name=resolved_resource_name,
                cleaning_report=report_payload,
                response_payload=result,
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Failed to persist add_resource_to_package log: %s", exc)
    return result


@app.post("/update-existing-resource", response_model=UpdateExistingResourceResponse)
async def update_existing_resource(
    file: UploadFile = File(...),
    resource_id: str = Form(...),
    resource_name: str = Form(""),
    resource_format: str = Form("CSV"),
    _: None = Depends(_require_auth_api),
) -> UpdateExistingResourceResponse:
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

    result = {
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
    try:
        save_workflow_log(
            WorkflowLog(
                workflow="update_existing_resource",
                source_filename=file.filename,
                source_content_type=file.content_type,
                source_size_bytes=len(raw),
                source_file_blob=raw,
                output_format="CSV",
                resource_id=resource_id.strip(),
                resource_name=resource_name.strip() or None,
                package_id=resource.get("package_id"),
                cleaning_report=report_payload,
                response_payload=result,
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Failed to persist update_existing_resource log: %s", exc)
    return result
