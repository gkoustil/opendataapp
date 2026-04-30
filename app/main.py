from __future__ import annotations

import os
import secrets
import uuid
from io import BytesIO
from pathlib import Path
import logging
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
import pandas as pd
from starlette.middleware.sessions import SessionMiddleware

from .db import (
    admin_reset_app_user_password,
    clear_user_saved_file_blob,
    create_signup_request,
    create_app_user,
    delete_app_user,
    delete_user_saved_file_entry,
    get_app_user_by_id,
    get_app_user_by_username,
    get_signup_request_by_id,
    get_user_saved_file_entry,
    get_workflow_file,
    init_db,
    list_app_users,
    list_signup_requests,
    list_user_saved_files,
    list_sent_datasets,
    save_workflow_log,
    save_admin_audit_event,
    update_signup_request_status,
    update_user_saved_workflow_log,
    update_app_user_profile,
    update_app_user_password,
)
from .ckan import build_ckan_client
from .cleaning import clean_dataframe, preview_rows, read_tabular_bytes
from .forms import CreatePackageUploadForm, get_license_options, get_service_unit_options
from .license_detection import detect_license_from_upload
from .models import AppUser, WorkflowLog
from .security import hash_password, verify_password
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
    allowed_ext = (
        ".csv",
        ".xlsx",
        ".xls",
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".xml",
        ".zip",
        ".json",
    )
    if not lowered.endswith(allowed_ext):
        raise HTTPException(
            status_code=400,
            detail=(
                "Supported uploads: CSV, Excel (.xlsx/.xls), PDF, PNG/JPG, XML, ZIP, JSON."
            ),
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


def _must_change_password(request: Request) -> bool:
    if bool(request.session.get("is_superadmin")):
        return False
    return bool(request.session.get("must_change_password"))


def _require_auth_page(request: Request) -> RedirectResponse | None:
    if _is_authenticated(request):
        if _must_change_password(request) and request.url.path != "/change-password":
            return RedirectResponse(url="/change-password", status_code=303)
        return None
    return RedirectResponse(url="/login", status_code=303)


def _require_auth_api(request: Request) -> None:
    if not _is_authenticated(request):
        raise HTTPException(status_code=401, detail="Authentication required.")
    if _must_change_password(request):
        raise HTTPException(status_code=403, detail="Password change required before using this endpoint.")


def _is_superadmin(request: Request) -> bool:
    return bool(request.session.get("is_superadmin"))


def _require_superadmin_api(request: Request) -> None:
    _require_auth_api(request)
    if not _is_superadmin(request):
        raise HTTPException(status_code=403, detail="Superadmin privileges required.")


def _require_superadmin_page(request: Request) -> RedirectResponse | None:
    redirect = _require_auth_page(request)
    if redirect:
        return redirect
    if _is_superadmin(request):
        return None
    return RedirectResponse(url="/datasets", status_code=303)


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
        context={"success": request.query_params.get("success", "")},
    )


@app.get("/guidelines", response_class=HTMLResponse)
def guidelines_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="guidelines.html",
    )


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request) -> HTMLResponse:
    if _is_authenticated(request):
        if _must_change_password(request):
            return RedirectResponse(url="/change-password", status_code=303)
        return RedirectResponse(url="/datasets", status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"error": "", "success": request.query_params.get("success", "")},
    )


@app.get("/signup", response_class=HTMLResponse)
def signup_page(request: Request) -> HTMLResponse:
    if _is_authenticated(request):
        if _must_change_password(request):
            return RedirectResponse(url="/change-password", status_code=303)
        return RedirectResponse(url="/datasets", status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="signup.html",
        context={
            "error": "",
            "success": "",
            "service_units": get_service_unit_options(),
        },
    )


@app.post("/signup", response_class=HTMLResponse)
def signup_submit(
    request: Request,
    email: str = Form(...),
    first_name: str = Form(...),
    last_name: str = Form(...),
    owner_org: str = Form(...),
) -> HTMLResponse:
    if _is_authenticated(request):
        return RedirectResponse(url="/datasets", status_code=303)

    service_units = get_service_unit_options()
    email_normalized = email.strip().lower()
    first_name_normalized = first_name.strip()
    last_name_normalized = last_name.strip()
    owner_org_normalized = owner_org.strip()
    owner_org_values = {opt["value"] for opt in service_units}

    if not email_normalized or "@" not in email_normalized:
        return templates.TemplateResponse(
            request=request,
            name="signup.html",
            context={"error": "Μη έγκυρο email.", "success": "", "service_units": service_units},
            status_code=400,
        )
    if not first_name_normalized or not last_name_normalized:
        return templates.TemplateResponse(
            request=request,
            name="signup.html",
            context={"error": "Συμπληρώστε όνομα και επώνυμο.", "success": "", "service_units": service_units},
            status_code=400,
        )
    if owner_org_normalized not in owner_org_values:
        return templates.TemplateResponse(
            request=request,
            name="signup.html",
            context={
                "error": "Επιλέξτε έγκυρη Διεύθυνση/Αυτοτελές.",
                "success": "",
                "service_units": service_units,
            },
            status_code=400,
        )

    try:
        create_signup_request(
            email=email_normalized,
            first_name=first_name_normalized,
            last_name=last_name_normalized,
            owner_org=owner_org_normalized,
        )
    except Exception:
        return templates.TemplateResponse(
            request=request,
            name="signup.html",
            context={
                "error": "Αποτυχία υποβολής αιτήματος εγγραφής.",
                "success": "",
                "service_units": service_units,
            },
            status_code=500,
        )

    return RedirectResponse(
        url="/?success=Το αίτημα εγγραφής στάλθηκε. Θα επικοινωνήσει διαχειριστής μαζί σας.",
        status_code=303,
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
    request.session["must_change_password"] = bool(user.get("must_change_password")) and not bool(
        user.get("is_superadmin")
    )
    if bool(user.get("must_change_password")) and not bool(user.get("is_superadmin")):
        return RedirectResponse(url="/change-password", status_code=303)
    return RedirectResponse(url="/datasets", status_code=303)


@app.get("/logout")
def logout(request: Request) -> RedirectResponse:
    request.session.clear()
    return RedirectResponse(url="/login", status_code=303)


@app.get("/change-password", response_class=HTMLResponse)
def change_password_page(request: Request) -> HTMLResponse:
    if not _is_authenticated(request):
        return RedirectResponse(url="/login", status_code=303)
    return templates.TemplateResponse(
        request=request,
        name="change_password.html",
        context={"error": "", "success": ""},
    )


@app.post("/change-password", response_class=HTMLResponse)
def change_password_submit(
    request: Request,
    current_password: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
) -> HTMLResponse:
    if not _is_authenticated(request):
        return RedirectResponse(url="/login", status_code=303)

    username = str(request.session.get("username") or "").strip()
    user = get_app_user_by_username(username)
    if not user:
        request.session.clear()
        return RedirectResponse(url="/login", status_code=303)

    stored_hash = str(user.get("password_hash") or "")
    if not verify_password(current_password, stored_hash):
        return templates.TemplateResponse(
            request=request,
            name="change_password.html",
            context={"error": "Ο τρέχων κωδικός δεν είναι σωστός.", "success": ""},
            status_code=400,
        )
    if new_password != confirm_password:
        return templates.TemplateResponse(
            request=request,
            name="change_password.html",
            context={"error": "Η επιβεβαίωση κωδικού δεν ταιριάζει.", "success": ""},
            status_code=400,
        )
    if len(new_password) < 8:
        return templates.TemplateResponse(
            request=request,
            name="change_password.html",
            context={"error": "Ο νέος κωδικός πρέπει να έχει τουλάχιστον 8 χαρακτήρες.", "success": ""},
            status_code=400,
        )
    if verify_password(new_password, stored_hash):
        return templates.TemplateResponse(
            request=request,
            name="change_password.html",
            context={"error": "Ο νέος κωδικός πρέπει να είναι διαφορετικός από τον τρέχοντα.", "success": ""},
            status_code=400,
        )

    updated = update_app_user_password(username=username, new_password_hash=hash_password(new_password))
    if not updated:
        return templates.TemplateResponse(
            request=request,
            name="change_password.html",
            context={"error": "Αποτυχία αλλαγής κωδικού. Προσπαθήστε ξανά.", "success": ""},
            status_code=500,
        )

    request.session.clear()
    return RedirectResponse(
        url="/login?success=Ο κωδικός άλλαξε επιτυχώς. Συνδεθείτε ξανά με τον νέο κωδικό.",
        status_code=303,
    )


@app.get("/admin/users/new", response_class=HTMLResponse)
def admin_new_user_page(request: Request) -> HTMLResponse:
    redirect = _require_superadmin_page(request)
    if redirect:
        return redirect

    service_units = get_service_unit_options()
    return templates.TemplateResponse(
        request=request,
        name="admin_new_user.html",
        context={"error": "", "success": "", "service_units": service_units},
    )


@app.get("/admin/users", response_class=HTMLResponse)
def admin_users_page(request: Request) -> HTMLResponse:
    redirect = _require_superadmin_page(request)
    if redirect:
        return redirect
    users = list_app_users(limit=2000)
    signup_requests = list_signup_requests(limit=2000)
    return templates.TemplateResponse(
        request=request,
        name="admin_users.html",
        context={
            "users": users,
            "signup_requests": signup_requests,
            "error": request.query_params.get("error", ""),
            "success": request.query_params.get("success", ""),
        },
    )


@app.post("/admin/signup-requests/{request_id}/approve")
def admin_approve_signup_request(request: Request, request_id: int) -> RedirectResponse:
    redirect = _require_superadmin_page(request)
    if redirect:
        return redirect

    signup_request = get_signup_request_by_id(request_id)
    if not signup_request:
        return RedirectResponse(url="/admin/users?error=Το αίτημα εγγραφής δεν βρέθηκε.", status_code=303)
    if str(signup_request.get("status") or "").strip().lower() != "pending":
        return RedirectResponse(url="/admin/users?error=Το αίτημα έχει ήδη επεξεργαστεί.", status_code=303)

    email = str(signup_request.get("email") or "").strip().lower()
    temporary_password = secrets.token_urlsafe(12)
    try:
        created_user_id = create_app_user(
            AppUser(
                username=email,
                password_hash=hash_password(temporary_password),
                email=email,
                first_name=str(signup_request.get("first_name") or "").strip(),
                last_name=str(signup_request.get("last_name") or "").strip(),
                owner_org=str(signup_request.get("owner_org") or "").strip(),
                must_change_password=True,
                is_superadmin=False,
                is_active=True,
            )
        )
    except ValueError as exc:
        return RedirectResponse(url=f"/admin/users?error={quote(str(exc))}", status_code=303)
    except Exception:
        return RedirectResponse(url="/admin/users?error=Αποτυχία δημιουργίας χρήστη από αίτημα.", status_code=303)

    if not update_signup_request_status(request_id, "approved"):
        return RedirectResponse(url="/admin/users?error=Αποτυχία ενημέρωσης κατάστασης αιτήματος.", status_code=303)

    return RedirectResponse(
        url=f"/admin/users/{created_user_id}?success="
        + quote(f"Το αίτημα εγκρίθηκε. Χρήστης: {email} | Προσωρινός κωδικός: {temporary_password}"),
        status_code=303,
    )


@app.post("/admin/signup-requests/{request_id}/reject")
def admin_reject_signup_request(request: Request, request_id: int) -> RedirectResponse:
    redirect = _require_superadmin_page(request)
    if redirect:
        return redirect

    signup_request = get_signup_request_by_id(request_id)
    if not signup_request:
        return RedirectResponse(url="/admin/users?error=Το αίτημα εγγραφής δεν βρέθηκε.", status_code=303)
    if str(signup_request.get("status") or "").strip().lower() != "pending":
        return RedirectResponse(url="/admin/users?error=Το αίτημα έχει ήδη επεξεργαστεί.", status_code=303)

    if not update_signup_request_status(request_id, "rejected"):
        return RedirectResponse(url="/admin/users?error=Αποτυχία απόρριψης αιτήματος.", status_code=303)

    return RedirectResponse(url="/admin/users?success=Το αίτημα απορρίφθηκε.", status_code=303)


@app.get("/admin/users/{user_id}", response_class=HTMLResponse)
def admin_user_details_page(request: Request, user_id: int) -> HTMLResponse:
    redirect = _require_superadmin_page(request)
    if redirect:
        return redirect
    user = get_app_user_by_id(user_id)
    if not user:
        return RedirectResponse(url="/admin/users?error=Ο χρήστης δεν βρέθηκε.", status_code=303)
    service_units = get_service_unit_options()
    return templates.TemplateResponse(
        request=request,
        name="admin_user_details.html",
        context={
            "user": user,
            "service_units": service_units,
            "error": request.query_params.get("error", ""),
            "success": request.query_params.get("success", ""),
        },
    )


@app.post("/admin/users/{user_id}/edit")
def admin_edit_user(
    request: Request,
    user_id: int,
    email: str = Form(...),
    first_name: str = Form(...),
    last_name: str = Form(...),
    owner_org: str = Form(""),
    is_superadmin: bool = Form(False),
    is_active: bool = Form(False),
    must_change_password: bool = Form(False),
) -> RedirectResponse:
    redirect = _require_superadmin_page(request)
    if redirect:
        return redirect

    existing = get_app_user_by_id(user_id)
    if not existing:
        return RedirectResponse(url="/admin/users?error=Ο χρήστης δεν βρέθηκε.", status_code=303)

    email_normalized = email.strip().lower()
    if not email_normalized or "@" not in email_normalized:
        return RedirectResponse(url=f"/admin/users/{user_id}?error=Μη έγκυρο email.", status_code=303)
    if not first_name.strip() or not last_name.strip():
        return RedirectResponse(url=f"/admin/users/{user_id}?error=Συμπληρώστε όνομα και επώνυμο.", status_code=303)

    current_username = str(request.session.get("username") or "").strip().lower()
    existing_username = str(existing.get("username") or "").strip().lower()
    if existing_username == current_username and not is_superadmin:
        return RedirectResponse(
            url=f"/admin/users/{user_id}?error=Δεν μπορείτε να αφαιρέσετε τον ρόλο superadmin από τον εαυτό σας.",
            status_code=303,
        )
    if existing_username == current_username and not is_active:
        return RedirectResponse(
            url=f"/admin/users/{user_id}?error=Δεν μπορείτε να απενεργοποιήσετε τον δικό σας λογαριασμό.",
            status_code=303,
        )

    try:
        updated = update_app_user_profile(
            user_id=user_id,
            email=email_normalized,
            first_name=first_name,
            last_name=last_name,
            owner_org=owner_org,
            is_superadmin=is_superadmin,
            is_active=is_active,
            must_change_password=(must_change_password and not is_superadmin),
        )
    except Exception:
        return RedirectResponse(url=f"/admin/users/{user_id}?error=Αποτυχία ενημέρωσης χρήστη.", status_code=303)

    if not updated:
        return RedirectResponse(url=f"/admin/users/{user_id}?error=Αποτυχία ενημέρωσης χρήστη.", status_code=303)

    if existing_username == current_username:
        request.session["is_superadmin"] = is_superadmin
        request.session["must_change_password"] = must_change_password
    return RedirectResponse(url=f"/admin/users/{user_id}?success=Ο χρήστης ενημερώθηκε.", status_code=303)


@app.post("/admin/users/{user_id}/delete")
def admin_delete_user(request: Request, user_id: int) -> RedirectResponse:
    redirect = _require_superadmin_page(request)
    if redirect:
        return redirect

    existing = get_app_user_by_id(user_id)
    if not existing:
        return RedirectResponse(url="/admin/users?error=Ο χρήστης δεν βρέθηκε.", status_code=303)

    current_username = str(request.session.get("username") or "").strip().lower()
    existing_username = str(existing.get("username") or "").strip().lower()
    if existing_username == current_username:
        return RedirectResponse(url=f"/admin/users/{user_id}?error=Δεν μπορείτε να διαγράψετε τον εαυτό σας.", status_code=303)

    if not delete_app_user(user_id):
        return RedirectResponse(url=f"/admin/users/{user_id}?error=Αποτυχία διαγραφής χρήστη.", status_code=303)

    return RedirectResponse(url="/admin/users?success=Ο χρήστης διαγράφηκε.", status_code=303)


@app.post("/admin/users/{user_id}/reset-password")
def admin_reset_user_password(
    request: Request,
    user_id: int,
    admin_password: str = Form(...),
) -> RedirectResponse:
    redirect = _require_superadmin_page(request)
    if redirect:
        return redirect

    current_username = str(request.session.get("username") or "").strip()
    admin_user = get_app_user_by_username(current_username)
    if not admin_user:
        request.session.clear()
        return RedirectResponse(url="/login", status_code=303)

    admin_stored_hash = str(admin_user.get("password_hash") or "")
    if not verify_password(admin_password, admin_stored_hash):
        return RedirectResponse(url=f"/admin/users/{user_id}?error=Λάθος κωδικός superadmin.", status_code=303)

    existing = get_app_user_by_id(user_id)
    if not existing:
        return RedirectResponse(url="/admin/users?error=Ο χρήστης δεν βρέθηκε.", status_code=303)
    if bool(existing.get("is_superadmin")):
        return RedirectResponse(url=f"/admin/users/{user_id}?error=Δεν επιτρέπεται reset σε superadmin.", status_code=303)

    temporary_password = secrets.token_urlsafe(12)
    updated = admin_reset_app_user_password(user_id=user_id, new_password_hash=hash_password(temporary_password))
    if not updated:
        return RedirectResponse(url=f"/admin/users/{user_id}?error=Αποτυχία reset κωδικού.", status_code=303)

    try:
        save_admin_audit_event(
            admin_username=current_username,
            target_username=str(existing.get("username") or ""),
            action="reset_password",
            details={"user_id": user_id, "forced_reset": True},
        )
    except Exception:
        pass

    return RedirectResponse(
        url=f"/admin/users/{user_id}?success=Νέος προσωρινός κωδικός για {existing.get('username')}: {temporary_password}",
        status_code=303,
    )


@app.post("/admin/users/new", response_class=HTMLResponse)
def admin_create_user(
    request: Request,
    email: str = Form(...),
    first_name: str = Form(...),
    last_name: str = Form(...),
    owner_org: str = Form(...),
) -> HTMLResponse:
    redirect = _require_superadmin_page(request)
    if redirect:
        return redirect

    service_units = get_service_unit_options()
    email_normalized = email.strip().lower()
    first_name_normalized = first_name.strip()
    last_name_normalized = last_name.strip()
    owner_org_normalized = owner_org.strip()

    if not email_normalized or "@" not in email_normalized:
        return templates.TemplateResponse(
            request=request,
            name="admin_new_user.html",
            context={"error": "Μη έγκυρο email.", "success": "", "service_units": service_units},
            status_code=400,
        )
    if not first_name_normalized or not last_name_normalized:
        return templates.TemplateResponse(
            request=request,
            name="admin_new_user.html",
            context={"error": "Συμπληρώστε όνομα και επώνυμο.", "success": "", "service_units": service_units},
            status_code=400,
        )

    owner_org_values = {opt["value"] for opt in service_units}
    if owner_org_normalized not in owner_org_values:
        return templates.TemplateResponse(
            request=request,
            name="admin_new_user.html",
            context={
                "error": "Επιλέξτε έγκυρη Διεύθυνση/Αυτοτελές.",
                "success": "",
                "service_units": service_units,
            },
            status_code=400,
        )

    temporary_password = secrets.token_urlsafe(12)
    try:
        create_user_id = create_app_user(
            AppUser(
                username=email_normalized,
                password_hash=hash_password(temporary_password),
                email=email_normalized,
                first_name=first_name_normalized,
                last_name=last_name_normalized,
                owner_org=owner_org_normalized,
                must_change_password=True,
                is_superadmin=False,
                is_active=True,
            )
        )
    except ValueError as exc:
        return templates.TemplateResponse(
            request=request,
            name="admin_new_user.html",
            context={"error": str(exc), "success": "", "service_units": service_units},
            status_code=400,
        )

    return templates.TemplateResponse(
        request=request,
        name="admin_new_user.html",
        context={
            "error": "",
            "success": (
                f"Ο χρήστης δημιουργήθηκε (id={create_user_id}, username={email_normalized}). "
                f"Προσωρινός κωδικός: {temporary_password}"
            ),
            "service_units": service_units,
        },
    )


@app.get("/datasets", response_class=HTMLResponse)
def datasets_form_page(request: Request) -> HTMLResponse:
    redirect = _require_auth_page(request)
    if redirect:
        return redirect

    username = str(request.session.get("username") or "").strip()
    user = get_app_user_by_username(username) if username else None
    is_superadmin = bool(user.get("is_superadmin")) if user else False

    saved_log_id_raw = str(request.query_params.get("saved_log_id", "") or "").strip()
    if saved_log_id_raw.isdigit():
        saved_entry = get_user_saved_file_entry(int(saved_log_id_raw))
        if saved_entry:
            entry_user = str(saved_entry.get("saved_user") or "").strip().lower()
            if is_superadmin or (username.strip().lower() == entry_user):
                current_params = dict(request.query_params.items())
                changed = False

                def set_if_missing(key: str, value: str) -> None:
                    nonlocal changed
                    if key in current_params and str(current_params.get(key) or "").strip():
                        return
                    normalized = str(value or "").strip()
                    if normalized:
                        current_params[key] = normalized
                        changed = True

                set_if_missing("workflow_mode", "create")
                set_if_missing("dataset_slug", str(saved_entry.get("dataset_slug") or ""))
                set_if_missing("title_el", str(saved_entry.get("saved_title") or ""))
                set_if_missing("title_en", str(saved_entry.get("saved_title_en") or ""))
                set_if_missing("notes_el", str(saved_entry.get("saved_notes_el") or ""))
                set_if_missing("notes_en", str(saved_entry.get("saved_notes_en") or ""))
                set_if_missing("dataset_type", str(saved_entry.get("saved_dataset_type") or ""))
                set_if_missing("license_id", str(saved_entry.get("saved_license_id") or ""))
                set_if_missing(
                    "applicable_legislation",
                    str(saved_entry.get("saved_applicable_legislation") or ""),
                )
                set_if_missing("owner_org", "thermi-2026")
                set_if_missing("service_unit", str(saved_entry.get("owner_org") or ""))
                set_if_missing("saved_source_filename", str(saved_entry.get("source_filename") or ""))
                set_if_missing("resource_name_create", Path(str(saved_entry.get("source_filename") or "")).stem)
                set_if_missing("saved_status", str(saved_entry.get("saved_status") or ""))

                if changed:
                    return RedirectResponse(url=f"/datasets?{urlencode(current_params)}", status_code=303)

    locked_service_unit = ""
    if user and not is_superadmin:
        locked_service_unit = str(user.get("owner_org") or "").strip()

    return templates.TemplateResponse(
        request=request,
        name="datasets.html",
        context={
            "locked_service_unit": locked_service_unit,
            "lock_service_unit_selection": bool(locked_service_unit),
        },
    )


@app.get("/datasets-history", response_class=HTMLResponse)
def datasets_page(request: Request) -> HTMLResponse:
    redirect = _require_auth_page(request)
    if redirect:
        return redirect
    username = str(request.session.get("username") or "").strip()
    user = get_app_user_by_username(username) if username else None
    is_superadmin = bool(user.get("is_superadmin")) if user else False
    user_owner_org = str(user.get("owner_org") or "").strip() if user else ""
    owner_org_filter = str(request.query_params.get("owner_org", "") or "").strip()

    base_url = os.getenv("CKAN_BASE_URL", "").rstrip("/")
    entries = list_sent_datasets(limit=1000)
    enriched = []
    for item in entries:
        item_owner_org = str(item.get("owner_org") or "").strip()
        if is_superadmin and owner_org_filter and item_owner_org != owner_org_filter:
            continue
        if not is_superadmin and user_owner_org and item_owner_org != user_owner_org:
            continue
        if not is_superadmin and not user_owner_org:
            continue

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
                "index_url": index_url if is_superadmin else None,
                "add_url": add_url,
                "datasets_url": datasets_url,
                "file_url": file_url,
            }
        )

    if is_superadmin:
        saved_entries = list_user_saved_files(username="", limit=1000, include_all=True)
    elif username:
        saved_entries = list_user_saved_files(username=username, limit=1000)
    else:
        saved_entries = []

    for item in saved_entries:
        log_id = item.get("id")
        item_owner_org = str(item.get("owner_org") or "").strip()
        if is_superadmin and owner_org_filter and item_owner_org != owner_org_filter:
            continue
        saved_status = str(item.get("saved_status") or "").strip().lower()
        saved_title = str(item.get("saved_title") or "").strip()
        saved_slug = str(item.get("dataset_slug") or "").strip()
        title_prefix = saved_title or saved_slug or "Αποθηκευμένο αρχείο"
        file_url = f"/datasets/file/{log_id}" if log_id is not None else None
        saved_edit_url = f"/datasets/saved/{log_id}/edit" if log_id is not None else None
        enriched.append(
            {
                "id": log_id,
                "created_at": item.get("created_at"),
                "dataset_slug": str(item.get("dataset_slug") or "").strip() or "—",
                "dataset_title": title_prefix,
                "owner_org": item.get("owner_org"),
                "package_id": None,
                "source_filename": item.get("source_filename"),
                "resource_id": None,
                "resource_name": None,
                "saved_status": saved_status,
                "dataset_url": None,
                "index_url": None,
                "add_url": None,
                "saved_edit_url": saved_edit_url,
                "is_saved_entry": True,
                "datasets_url": None,
                "file_url": file_url,
            }
        )

    min_dt = datetime.min.replace(tzinfo=timezone.utc)
    enriched.sort(key=lambda row: row.get("created_at") or min_dt, reverse=True)
    return templates.TemplateResponse(
        request=request,
        name="datasets_history.html",
        context={
            "datasets": enriched,
            "is_superadmin": is_superadmin,
            "owner_org_filter": owner_org_filter,
            "service_units": get_service_unit_options() if is_superadmin else [],
            "success": request.query_params.get("success", ""),
            "error": request.query_params.get("error", ""),
        },
    )


@app.get("/datasets/saved/{log_id}/edit")
def edit_saved_dataset(log_id: int, request: Request) -> RedirectResponse:
    redirect = _require_auth_page(request)
    if redirect:
        return redirect

    username = str(request.session.get("username") or "").strip()
    user = get_app_user_by_username(username) if username else None
    is_superadmin = bool(user.get("is_superadmin")) if user else False

    entry = get_user_saved_file_entry(log_id)
    if not entry:
        return RedirectResponse(url="/datasets-history?error=Η αποθηκευμένη εγγραφή δεν βρέθηκε.", status_code=303)

    entry_user = str(entry.get("saved_user") or "").strip().lower()
    if not is_superadmin and entry_user != username.strip().lower():
        return RedirectResponse(url="/datasets-history?error=Δεν επιτρέπεται η επεξεργασία αυτής της εγγραφής.", status_code=303)

    params: dict[str, str] = {"workflow_mode": "create", "saved_log_id": str(log_id)}

    def add_if_value(key: str, value: object) -> None:
        normalized = str(value or "").strip()
        if normalized:
            params[key] = normalized

    add_if_value("dataset_slug", entry.get("dataset_slug"))
    add_if_value("title_el", entry.get("saved_title"))
    add_if_value("title_en", entry.get("saved_title_en"))
    add_if_value("notes_el", entry.get("saved_notes_el"))
    add_if_value("notes_en", entry.get("saved_notes_en"))
    add_if_value("dataset_type", entry.get("saved_dataset_type"))
    add_if_value("license_id", entry.get("saved_license_id"))
    add_if_value("applicable_legislation", entry.get("saved_applicable_legislation"))
    add_if_value("owner_org", "thermi-2026")
    add_if_value("service_unit", entry.get("owner_org"))
    add_if_value("saved_source_filename", entry.get("source_filename"))
    add_if_value("saved_status", entry.get("saved_status"))

    source_filename = str(entry.get("source_filename") or "").strip()
    if source_filename:
        add_if_value("resource_name_create", Path(source_filename).stem)

    return RedirectResponse(url=f"/datasets?{urlencode(params)}", status_code=303)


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
    if not isinstance(file_blob, (bytes, bytearray)) or len(file_blob) == 0:
        raise HTTPException(status_code=404, detail="File content not available.")

    filename_safe = filename.replace('"', "")
    filename_encoded = quote(filename_safe)
    headers = {
        "Content-Disposition": f"attachment; filename=\"{filename_safe}\"; filename*=UTF-8''{filename_encoded}",
    }
    return Response(content=bytes(file_blob), media_type=content_type, headers=headers)


@app.post("/datasets-history/saved/{log_id}/delete")
def delete_saved_file_entry(log_id: int, request: Request) -> RedirectResponse:
    redirect = _require_auth_page(request)
    if redirect:
        return redirect

    entry = get_user_saved_file_entry(log_id)
    if not entry:
        return RedirectResponse(url="/datasets-history?error=Η αποθηκευμένη εγγραφή δεν βρέθηκε.", status_code=303)

    username = str(request.session.get("username") or "").strip().lower()
    is_superadmin = bool(request.session.get("is_superadmin"))
    entry_user = str(entry.get("saved_user") or "").strip().lower()
    if not is_superadmin and entry_user != username:
        return RedirectResponse(url="/datasets-history?error=Δεν επιτρέπεται η διαγραφή αυτής της εγγραφής.", status_code=303)

    if not delete_user_saved_file_entry(log_id):
        return RedirectResponse(url="/datasets-history?error=Αποτυχία διαγραφής αποθηκευμένης εγγραφής.", status_code=303)

    return RedirectResponse(url="/datasets-history?success=Η αποθηκευμένη εγγραφή διαγράφηκε.", status_code=303)


@app.post("/api/datasets-history/saved/{log_id}/delete")
def delete_saved_file_entry_api(log_id: int, request: Request) -> dict[str, object]:
    redirect = _require_auth_page(request)
    if redirect:
        raise HTTPException(status_code=401, detail="Authentication required.")

    entry = get_user_saved_file_entry(log_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Saved entry not found.")

    username = str(request.session.get("username") or "").strip().lower()
    is_superadmin = bool(request.session.get("is_superadmin"))
    entry_user = str(entry.get("saved_user") or "").strip().lower()
    if not is_superadmin and entry_user != username:
        raise HTTPException(status_code=403, detail="Not allowed to delete this entry.")

    if not clear_user_saved_file_blob(log_id):
        raise HTTPException(status_code=500, detail="Failed to delete saved file.")

    return {"ok": True}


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


@app.post("/validate-saved-file", response_model=ValidateFileResponse)
async def validate_saved_file(
    request: Request,
    log_id: int = Form(...),
    _: None = Depends(_require_auth_api),
) -> ValidateFileResponse:
    row = get_workflow_file(log_id)
    if not row:
        raise HTTPException(status_code=404, detail="Saved file not found.")

    filename = str(row.get("source_filename") or "")
    file_blob = row.get("source_file_blob")
    if not isinstance(file_blob, (bytes, bytearray)) or len(file_blob) == 0 or not filename:
        raise HTTPException(status_code=404, detail="Saved file content not available.")
    raw = bytes(file_blob)
    _require_supported_file(filename)
    _ensure_single_sheet_excel(filename, raw)

    df = read_tabular_bytes(raw, filename)
    cleaned_df, report = clean_dataframe(df)
    report_payload = {
        "rows_in": report.rows_in,
        "rows_out": report.rows_out,
        "empty_rows_removed": report.empty_rows_removed,
        "duplicate_rows_removed": report.duplicate_rows_removed,
        "columns": report.columns,
        "original_columns": report.original_columns,
    }
    license_detection = detect_license_from_upload(raw, filename)
    return {
        "source_filename": filename,
        "output_format": "CSV",
        "report": report_payload,
        "preview": preview_rows(cleaned_df, max_rows=10),
        "license_detection": license_detection,
    }


@app.post("/save-user-file-status")
async def save_user_file_status(
    request: Request,
    file: UploadFile | None = File(None),
    status: str = Form(...),
    decision_note: str = Form(""),
    dataset_slug: str = Form(""),
    title_el: str = Form(""),
    title_en: str = Form(""),
    notes_el: str = Form(""),
    notes_en: str = Form(""),
    dataset_type: str = Form(""),
    license_id: str = Form(""),
    applicable_legislation: str = Form(""),
    saved_log_id: str = Form(""),
    _: None = Depends(_require_auth_api),
) -> dict[str, object]:
    normalized_status = status.strip().lower()
    if normalized_status not in {"ready", "has_errors"}:
        raise HTTPException(status_code=400, detail="Invalid status.")

    username = str(request.session.get("username") or "").strip()
    user = get_app_user_by_username(username) if username else None
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    target_log_id = int(saved_log_id.strip()) if saved_log_id.strip() else None
    existing_saved_entry: dict[str, object] | None = None

    if target_log_id is not None:
        existing_saved_entry = get_user_saved_file_entry(target_log_id)
        if not existing_saved_entry:
            raise HTTPException(status_code=404, detail="Saved entry not found.")
        saved_user = str(existing_saved_entry.get("saved_user") or "").strip().lower()
        if not bool(user.get("is_superadmin")) and saved_user != username.strip().lower():
            raise HTTPException(status_code=403, detail="Not allowed to update this saved entry.")

    source_filename = ""
    source_content_type = "application/octet-stream"
    raw = b""

    if file is not None and (file.filename or "").strip():
        source_filename = str(file.filename or "").strip()
        source_content_type = str(file.content_type or "application/octet-stream")
        _require_supported_file(source_filename)
        raw = await file.read()
        if not raw:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    elif target_log_id is not None:
        existing_blob = existing_saved_entry.get("source_file_blob") if existing_saved_entry else None
        existing_name = str((existing_saved_entry or {}).get("source_filename") or "").strip()
        if not isinstance(existing_blob, (bytes, bytearray)) or len(existing_blob) == 0 or not existing_name:
            raise HTTPException(status_code=400, detail="Saved entry has no file. Upload a file first.")
        source_filename = existing_name
        source_content_type = str(
            (existing_saved_entry or {}).get("source_content_type") or "application/octet-stream"
        )
        raw = bytes(existing_blob)
        _require_supported_file(source_filename)
    else:
        raise HTTPException(status_code=400, detail="Select at least one CSV/Excel file.")

    if existing_saved_entry:
        owner_org_for_save = str(existing_saved_entry.get("owner_org") or "").strip()
    else:
        owner_org_for_save = str(user.get("owner_org") or "").strip()

    validation_error = ""
    report_payload: dict[str, object] = {}
    preview_payload: list[dict[str, object]] = []
    try:
        _ensure_single_sheet_excel(source_filename, raw)
        df = read_tabular_bytes(raw, source_filename)
        cleaned_df, report = clean_dataframe(df)
        report_payload = {
            "rows_in": report.rows_in,
            "rows_out": report.rows_out,
            "empty_rows_removed": report.empty_rows_removed,
            "duplicate_rows_removed": report.duplicate_rows_removed,
            "columns": report.columns,
            "original_columns": report.original_columns,
        }
        preview_payload = preview_rows(cleaned_df, max_rows=10)
    except Exception as exc:  # noqa: BLE001
        validation_error = str(exc)
        if normalized_status == "ready":
            raise HTTPException(status_code=400, detail="File validation failed. Cannot save as ready.") from exc

    result = {
        "workflow": "user_file_status",
        "status": normalized_status,
        "user": username,
        "dataset_slug": dataset_slug.strip(),
        "title_el": title_el.strip(),
        "title_en": title_en.strip(),
        "notes_el": notes_el.strip(),
        "notes_en": notes_en.strip(),
        "dataset_type": dataset_type.strip(),
        "license_id": license_id.strip(),
        "applicable_legislation": applicable_legislation.strip(),
        "decision_note": decision_note.strip(),
        "validation_error": validation_error or None,
        "report": report_payload,
        "preview": preview_payload,
    }
    log_entry = WorkflowLog(
        workflow="user_file_status",
        source_filename=source_filename,
        source_content_type=source_content_type,
        source_size_bytes=len(raw),
        source_file_blob=raw,
        output_format="CSV",
        dataset_slug=dataset_slug.strip() or None,
        title_el=title_el.strip() or None,
        title_en=title_en.strip() or None,
        notes_el=notes_el.strip() or None,
        notes_en=notes_en.strip() or None,
        dataset_type=dataset_type.strip() or None,
        license_id=license_id.strip() or None,
        applicable_legislation=applicable_legislation.strip() or None,
        owner_org=owner_org_for_save or None,
        cleaning_report=report_payload,
        response_payload=result,
    )
    try:
        if target_log_id is not None:
            existing = get_user_saved_file_entry(target_log_id)
            if not existing:
                raise HTTPException(status_code=404, detail="Saved entry not found.")
            saved_user = str(existing.get("saved_user") or "").strip().lower()
            if not bool(user.get("is_superadmin")) and saved_user != username.strip().lower():
                raise HTTPException(status_code=403, detail="Not allowed to update this saved entry.")
            if not update_user_saved_workflow_log(target_log_id, log_entry):
                raise HTTPException(status_code=500, detail="Failed to update saved entry.")
        else:
            save_workflow_log(log_entry)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("Failed to persist user_file_status log: %s", exc)

    return {
        "ok": True,
        "status": normalized_status,
        "validation_error": validation_error or None,
    }


@app.post("/create-package-upload", response_model=CreatePackageUploadResponse)
async def create_package_upload(
    file: UploadFile = File(...),
    form_data: CreatePackageUploadForm = Depends(CreatePackageUploadForm.as_form),
    _: None = Depends(_require_superadmin_api),
) -> CreatePackageUploadResponse:
    if not form_data.dataset_slug or not form_data.owner_org:
        raise HTTPException(status_code=400, detail="dataset_slug and owner_org are required.")
    if not form_data.title_el or not form_data.notes_el:
        raise HTTPException(status_code=400, detail="title_el and notes_el are required.")
    if not form_data.service_unit.strip():
        raise HTTPException(status_code=400, detail="service_unit is required.")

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
    extra_fields["publisher"] = [
        {
            "name": form_data.service_unit.strip(),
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
    _: None = Depends(_require_superadmin_api),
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
    _: None = Depends(_require_superadmin_api),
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
    delete_user_saved_file_entry,
    clear_user_saved_file_blob,
    delete_user_saved_file_entry,
