from __future__ import annotations

import os
from pathlib import Path
import math

from dotenv import load_dotenv
from psycopg import connect
from psycopg.types.json import Jsonb

from .models import AppUser, WorkflowLog

PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env", override=False)


def _db_url() -> str:
    url = os.getenv("APP_DB_URL", "").strip() or os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError(
            "Missing APP_DB_URL (or DATABASE_URL) for PostgreSQL connection. "
            "Example: postgresql://user:password@localhost:5432/opendataapp"
        )
    return url


def _sanitize_json(value: object) -> object:
    if isinstance(value, dict):
        return {str(k): _sanitize_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_json(v) for v in value]
    if isinstance(value, tuple):
        return [_sanitize_json(v) for v in value]
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    return value


def init_db() -> None:
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS workflow_logs (
                    id BIGSERIAL PRIMARY KEY,
                    created_at TIMESTAMPTZ NOT NULL,
                    workflow TEXT NOT NULL,
                    source_filename TEXT,
                    source_content_type TEXT,
                    source_size_bytes BIGINT NOT NULL,
                    source_file_blob BYTEA NOT NULL,
                    output_format TEXT NOT NULL,
                    dataset_slug TEXT,
                    owner_org TEXT,
                    applicable_legislation TEXT,
                    title_el TEXT,
                    title_en TEXT,
                    notes_el TEXT,
                    notes_en TEXT,
                    dataset_type TEXT,
                    license_id TEXT,
                    package_id TEXT,
                    resource_id TEXT,
                    resource_name TEXT,
                    cleaning_report_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                    response_payload_json JSONB NOT NULL DEFAULT '{}'::jsonb
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS app_users (
                    id BIGSERIAL PRIMARY KEY,
                    created_at TIMESTAMPTZ NOT NULL,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    email TEXT,
                    first_name TEXT,
                    last_name TEXT,
                    owner_org TEXT,
                    must_change_password BOOLEAN NOT NULL DEFAULT FALSE,
                    is_superadmin BOOLEAN NOT NULL DEFAULT FALSE,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS app_user_admin_audit (
                    id BIGSERIAL PRIMARY KEY,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    admin_username TEXT NOT NULL,
                    target_username TEXT NOT NULL,
                    action TEXT NOT NULL,
                    details_json JSONB NOT NULL DEFAULT '{}'::jsonb
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS app_signup_requests (
                    id BIGSERIAL PRIMARY KEY,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    email TEXT NOT NULL,
                    first_name TEXT NOT NULL,
                    last_name TEXT NOT NULL,
                    owner_org TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                )
                """
            )
            # Backwards-compatible migration for previously created app_users with email.
            cur.execute(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name='app_users' AND column_name='email'
                    ) THEN
                        ALTER TABLE app_users ADD COLUMN email TEXT;
                    END IF;
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name='app_users' AND column_name='first_name'
                    ) THEN
                        ALTER TABLE app_users ADD COLUMN first_name TEXT;
                    END IF;
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name='app_users' AND column_name='last_name'
                    ) THEN
                        ALTER TABLE app_users ADD COLUMN last_name TEXT;
                    END IF;
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name='app_users' AND column_name='owner_org'
                    ) THEN
                        ALTER TABLE app_users ADD COLUMN owner_org TEXT;
                    END IF;
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name='app_users' AND column_name='must_change_password'
                    ) THEN
                        ALTER TABLE app_users ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT FALSE;
                    END IF;
                    IF EXISTS (
                        SELECT 1
                        FROM information_schema.columns
                        WHERE table_name='app_users' AND column_name='email'
                    ) THEN
                        ALTER TABLE app_users ALTER COLUMN email DROP NOT NULL;
                        ALTER TABLE app_users DROP CONSTRAINT IF EXISTS app_users_email_key;
                    END IF;
                END
                $$;
                """
            )
        conn.commit()


def save_workflow_log(entry: WorkflowLog) -> None:
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO workflow_logs (
                    created_at,
                    workflow,
                    source_filename,
                    source_content_type,
                    source_size_bytes,
                    source_file_blob,
                    output_format,
                    dataset_slug,
                    owner_org,
                    applicable_legislation,
                    title_el,
                    title_en,
                    notes_el,
                    notes_en,
                    dataset_type,
                    license_id,
                    package_id,
                    resource_id,
                    resource_name,
                    cleaning_report_json,
                    response_payload_json
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    entry.created_at,
                    entry.workflow,
                    entry.source_filename,
                    entry.source_content_type,
                    entry.source_size_bytes,
                    entry.source_file_blob,
                    entry.output_format,
                    entry.dataset_slug,
                    entry.owner_org,
                    entry.applicable_legislation,
                    entry.title_el,
                    entry.title_en,
                    entry.notes_el,
                    entry.notes_en,
                    entry.dataset_type,
                    entry.license_id,
                    entry.package_id,
                    entry.resource_id,
                    entry.resource_name,
                    Jsonb(_sanitize_json(entry.cleaning_report or {})),
                    Jsonb(_sanitize_json(entry.response_payload or {})),
                ),
            )
        conn.commit()


def update_user_saved_workflow_log(log_id: int, entry: WorkflowLog) -> bool:
    query = """
        UPDATE workflow_logs
        SET
            source_filename = %s,
            source_content_type = %s,
            source_size_bytes = %s,
            source_file_blob = %s,
            output_format = %s,
            dataset_slug = %s,
            owner_org = %s,
            applicable_legislation = %s,
            title_el = %s,
            title_en = %s,
            notes_el = %s,
            notes_en = %s,
            dataset_type = %s,
            license_id = %s,
            package_id = %s,
            resource_id = %s,
            resource_name = %s,
            cleaning_report_json = %s,
            response_payload_json = %s
        WHERE id = %s
          AND workflow = 'user_file_status'
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(
                query,
                (
                    entry.source_filename,
                    entry.source_content_type,
                    entry.source_size_bytes,
                    entry.source_file_blob,
                    entry.output_format,
                    entry.dataset_slug,
                    entry.owner_org,
                    entry.applicable_legislation,
                    entry.title_el,
                    entry.title_en,
                    entry.notes_el,
                    entry.notes_en,
                    entry.dataset_type,
                    entry.license_id,
                    entry.package_id,
                    entry.resource_id,
                    entry.resource_name,
                    Jsonb(_sanitize_json(entry.cleaning_report or {})),
                    Jsonb(_sanitize_json(entry.response_payload or {})),
                    int(log_id),
                ),
            )
            updated = cur.rowcount
        conn.commit()
    return updated > 0


def list_sent_datasets(limit: int = 500) -> list[dict[str, object]]:
    query = """
        SELECT
            id,
            created_at,
            COALESCE(dataset_slug, response_payload_json->'dataset'->>'name') AS dataset_slug,
            COALESCE(title_el, response_payload_json->'dataset'->>'title') AS dataset_title,
            owner_org,
            COALESCE(package_id, response_payload_json->'dataset'->>'id') AS package_id,
            source_filename,
            COALESCE(resource_id, response_payload_json->'resource'->>'id') AS resource_id,
            COALESCE(resource_name, response_payload_json->'resource'->>'name') AS resource_name
        FROM workflow_logs
        WHERE workflow = 'create_package_upload'
        ORDER BY created_at DESC
        LIMIT %s
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(query, (max(1, int(limit)),))
            rows = cur.fetchall()

    results: list[dict[str, object]] = []
    for row in rows:
        results.append(
            {
                "id": row[0],
                "created_at": row[1],
                "dataset_slug": row[2],
                "dataset_title": row[3],
                "owner_org": row[4],
                "package_id": row[5],
                "source_filename": row[6],
                "resource_id": row[7],
                "resource_name": row[8],
            }
        )
    return results


def list_user_saved_files(username: str, limit: int = 500, include_all: bool = False) -> list[dict[str, object]]:
    if include_all:
        query = """
            SELECT
                id,
                created_at,
                COALESCE(dataset_slug, response_payload_json->>'dataset_slug') AS dataset_slug,
                COALESCE(title_el, response_payload_json->>'title_el') AS saved_title,
                COALESCE(title_en, response_payload_json->>'title_en') AS saved_title_en,
                COALESCE(notes_el, response_payload_json->>'notes_el') AS saved_notes_el,
                COALESCE(notes_en, response_payload_json->>'notes_en') AS saved_notes_en,
                COALESCE(dataset_type, response_payload_json->>'dataset_type') AS saved_dataset_type,
                COALESCE(license_id, response_payload_json->>'license_id') AS saved_license_id,
                COALESCE(applicable_legislation, response_payload_json->>'applicable_legislation') AS saved_applicable_legislation,
                source_filename,
                owner_org,
                response_payload_json->>'status' AS saved_status,
                response_payload_json->>'user' AS saved_user
            FROM workflow_logs
            WHERE workflow = 'user_file_status'
            ORDER BY created_at DESC
            LIMIT %s
        """
    else:
        query = """
            SELECT
                id,
                created_at,
                COALESCE(dataset_slug, response_payload_json->>'dataset_slug') AS dataset_slug,
                COALESCE(title_el, response_payload_json->>'title_el') AS saved_title,
                COALESCE(title_en, response_payload_json->>'title_en') AS saved_title_en,
                COALESCE(notes_el, response_payload_json->>'notes_el') AS saved_notes_el,
                COALESCE(notes_en, response_payload_json->>'notes_en') AS saved_notes_en,
                COALESCE(dataset_type, response_payload_json->>'dataset_type') AS saved_dataset_type,
                COALESCE(license_id, response_payload_json->>'license_id') AS saved_license_id,
                COALESCE(applicable_legislation, response_payload_json->>'applicable_legislation') AS saved_applicable_legislation,
                source_filename,
                owner_org,
                response_payload_json->>'status' AS saved_status,
                response_payload_json->>'user' AS saved_user
            FROM workflow_logs
            WHERE workflow = 'user_file_status'
              AND response_payload_json->>'user' = %s
            ORDER BY created_at DESC
            LIMIT %s
        """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            if include_all:
                cur.execute(query, (max(1, int(limit)),))
            else:
                cur.execute(query, (username.strip(), max(1, int(limit))))
            rows = cur.fetchall()

    results: list[dict[str, object]] = []
    for row in rows:
        results.append(
            {
                "id": row[0],
                "created_at": row[1],
                "dataset_slug": row[2],
                "saved_title": row[3],
                "saved_title_en": row[4],
                "saved_notes_el": row[5],
                "saved_notes_en": row[6],
                "saved_dataset_type": row[7],
                "saved_license_id": row[8],
                "saved_applicable_legislation": row[9],
                "source_filename": row[10],
                "owner_org": row[11],
                "saved_status": row[12],
                "saved_user": row[13],
            }
        )
    return results


def get_workflow_file(log_id: int) -> dict[str, object] | None:
    query = """
        SELECT id, source_filename, source_content_type, source_file_blob
        FROM workflow_logs
        WHERE id = %s
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(query, (int(log_id),))
            row = cur.fetchone()
    if not row:
        return None
    return {
        "id": row[0],
        "source_filename": row[1],
        "source_content_type": row[2],
        "source_file_blob": row[3],
    }


def get_app_user_by_username(username: str) -> dict[str, object] | None:
    query = """
        SELECT
            id,
            created_at,
            username,
            password_hash,
            email,
            first_name,
            last_name,
            owner_org,
            must_change_password,
            is_superadmin,
            is_active
        FROM app_users
        WHERE username = %s
        LIMIT 1
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(query, (username.strip(),))
            row = cur.fetchone()
    if not row:
        return None
    return {
        "id": row[0],
        "created_at": row[1],
        "username": row[2],
        "password_hash": row[3],
        "email": row[4],
        "first_name": row[5],
        "last_name": row[6],
        "owner_org": row[7],
        "must_change_password": row[8],
        "is_superadmin": row[9],
        "is_active": row[10],
    }


def create_app_user(user: AppUser) -> int:
    existing = get_app_user_by_username(user.username)
    if existing:
        raise ValueError(f"User '{user.username}' already exists.")

    query = """
        INSERT INTO app_users (
            created_at,
            username,
            password_hash,
            email,
            first_name,
            last_name,
            owner_org,
            must_change_password,
            is_superadmin,
            is_active
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(
                query,
                (
                    user.created_at,
                    user.username.strip(),
                    user.password_hash,
                    user.email,
                    user.first_name,
                    user.last_name,
                    user.owner_org,
                    user.must_change_password,
                    user.is_superadmin,
                    user.is_active,
                ),
            )
            row = cur.fetchone()
        conn.commit()
    if not row:
        raise RuntimeError("Failed to create user.")
    return int(row[0])


def update_app_user_password(username: str, new_password_hash: str) -> bool:
    query = """
        UPDATE app_users
        SET password_hash = %s,
            must_change_password = FALSE
        WHERE username = %s
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(query, (new_password_hash, username.strip()))
            updated = cur.rowcount
        conn.commit()
    return updated > 0


def list_app_users(limit: int = 1000) -> list[dict[str, object]]:
    query = """
        SELECT
            id,
            created_at,
            username,
            email,
            first_name,
            last_name,
            owner_org,
            must_change_password,
            is_superadmin,
            is_active
        FROM app_users
        WHERE is_superadmin = FALSE
        ORDER BY created_at DESC
        LIMIT %s
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(query, (max(1, int(limit)),))
            rows = cur.fetchall()
    results: list[dict[str, object]] = []
    for row in rows:
        results.append(
            {
                "id": row[0],
                "created_at": row[1],
                "username": row[2],
                "email": row[3],
                "first_name": row[4],
                "last_name": row[5],
                "owner_org": row[6],
                "must_change_password": row[7],
                "is_superadmin": row[8],
                "is_active": row[9],
            }
        )
    return results


def get_app_user_by_id(user_id: int) -> dict[str, object] | None:
    query = """
        SELECT
            id,
            created_at,
            username,
            email,
            first_name,
            last_name,
            owner_org,
            must_change_password,
            is_superadmin,
            is_active
        FROM app_users
        WHERE id = %s
        LIMIT 1
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(query, (int(user_id),))
            row = cur.fetchone()
    if not row:
        return None
    return {
        "id": row[0],
        "created_at": row[1],
        "username": row[2],
        "email": row[3],
        "first_name": row[4],
        "last_name": row[5],
        "owner_org": row[6],
        "must_change_password": row[7],
        "is_superadmin": row[8],
        "is_active": row[9],
    }


def update_app_user_profile(
    user_id: int,
    email: str,
    first_name: str,
    last_name: str,
    owner_org: str,
    is_superadmin: bool,
    is_active: bool,
    must_change_password: bool,
) -> bool:
    query = """
        UPDATE app_users
        SET
            username = %s,
            email = %s,
            first_name = %s,
            last_name = %s,
            owner_org = %s,
            is_superadmin = %s,
            is_active = %s,
            must_change_password = %s
        WHERE id = %s
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(
                query,
                (
                    email.strip().lower(),
                    email.strip().lower(),
                    first_name.strip(),
                    last_name.strip(),
                    owner_org.strip(),
                    is_superadmin,
                    is_active,
                    must_change_password,
                    int(user_id),
                ),
            )
            updated = cur.rowcount
        conn.commit()
    return updated > 0


def delete_app_user(user_id: int) -> bool:
    query = "DELETE FROM app_users WHERE id = %s"
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(query, (int(user_id),))
            deleted = cur.rowcount
        conn.commit()
    return deleted > 0


def admin_reset_app_user_password(user_id: int, new_password_hash: str) -> bool:
    query = """
        UPDATE app_users
        SET password_hash = %s,
            must_change_password = TRUE
        WHERE id = %s
          AND is_superadmin = FALSE
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(query, (new_password_hash, int(user_id)))
            updated = cur.rowcount
        conn.commit()
    return updated > 0


def save_admin_audit_event(
    admin_username: str,
    target_username: str,
    action: str,
    details: dict[str, object] | None = None,
) -> None:
    query = """
        INSERT INTO app_user_admin_audit (admin_username, target_username, action, details_json)
        VALUES (%s, %s, %s, %s)
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(
                query,
                (
                    admin_username.strip(),
                    target_username.strip(),
                    action.strip(),
                    Jsonb(_sanitize_json(details or {})),
                ),
            )
        conn.commit()


def create_signup_request(
    *,
    email: str,
    first_name: str,
    last_name: str,
    owner_org: str,
) -> int:
    query = """
        INSERT INTO app_signup_requests (
            email,
            first_name,
            last_name,
            owner_org,
            status
        ) VALUES (%s, %s, %s, %s, 'pending')
        RETURNING id
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(
                query,
                (
                    email.strip().lower(),
                    first_name.strip(),
                    last_name.strip(),
                    owner_org.strip(),
                ),
            )
            row = cur.fetchone()
        conn.commit()
    if not row:
        raise RuntimeError("Failed to create signup request.")
    return int(row[0])


def list_signup_requests(limit: int = 2000) -> list[dict[str, object]]:
    query = """
        SELECT
            id,
            created_at,
            email,
            first_name,
            last_name,
            owner_org,
            status
        FROM app_signup_requests
        ORDER BY created_at DESC
        LIMIT %s
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(query, (max(1, int(limit)),))
            rows = cur.fetchall()

    results: list[dict[str, object]] = []
    for row in rows:
        results.append(
            {
                "id": row[0],
                "created_at": row[1],
                "email": row[2],
                "first_name": row[3],
                "last_name": row[4],
                "owner_org": row[5],
                "status": row[6],
            }
        )
    return results


def get_signup_request_by_id(request_id: int) -> dict[str, object] | None:
    query = """
        SELECT
            id,
            created_at,
            email,
            first_name,
            last_name,
            owner_org,
            status
        FROM app_signup_requests
        WHERE id = %s
        LIMIT 1
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(query, (int(request_id),))
            row = cur.fetchone()
    if not row:
        return None
    return {
        "id": row[0],
        "created_at": row[1],
        "email": row[2],
        "first_name": row[3],
        "last_name": row[4],
        "owner_org": row[5],
        "status": row[6],
    }


def update_signup_request_status(request_id: int, status: str) -> bool:
    normalized = status.strip().lower()
    if normalized not in {"approved", "rejected"}:
        return False
    query = """
        UPDATE app_signup_requests
        SET status = %s
        WHERE id = %s
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(query, (normalized, int(request_id)))
            updated = cur.rowcount
        conn.commit()
    return updated > 0


def get_user_saved_file_entry(log_id: int) -> dict[str, object] | None:
    query = """
        SELECT
            id,
            source_filename,
            source_content_type,
            source_size_bytes,
            source_file_blob,
            owner_org,
            COALESCE(dataset_slug, response_payload_json->>'dataset_slug') AS dataset_slug,
            COALESCE(title_el, response_payload_json->>'title_el') AS saved_title,
            COALESCE(title_en, response_payload_json->>'title_en') AS saved_title_en,
            COALESCE(notes_el, response_payload_json->>'notes_el') AS saved_notes_el,
            COALESCE(notes_en, response_payload_json->>'notes_en') AS saved_notes_en,
            COALESCE(dataset_type, response_payload_json->>'dataset_type') AS saved_dataset_type,
            COALESCE(license_id, response_payload_json->>'license_id') AS saved_license_id,
            COALESCE(applicable_legislation, response_payload_json->>'applicable_legislation') AS saved_applicable_legislation,
            response_payload_json->>'user' AS saved_user,
            response_payload_json->>'status' AS saved_status
        FROM workflow_logs
        WHERE id = %s
          AND workflow = 'user_file_status'
        LIMIT 1
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(query, (int(log_id),))
            row = cur.fetchone()
    if not row:
        return None
    return {
        "id": row[0],
        "source_filename": row[1],
        "source_content_type": row[2],
        "source_size_bytes": row[3],
        "source_file_blob": row[4],
        "owner_org": row[5],
        "dataset_slug": row[6],
        "saved_title": row[7],
        "saved_title_en": row[8],
        "saved_notes_el": row[9],
        "saved_notes_en": row[10],
        "saved_dataset_type": row[11],
        "saved_license_id": row[12],
        "saved_applicable_legislation": row[13],
        "saved_user": row[14],
        "saved_status": row[15],
    }


def delete_user_saved_file_entry(log_id: int) -> bool:
    query = """
        DELETE FROM workflow_logs
        WHERE id = %s
          AND workflow = 'user_file_status'
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(query, (int(log_id),))
            deleted = cur.rowcount
        conn.commit()
    return deleted > 0


def clear_user_saved_file_blob(log_id: int) -> bool:
    query = """
        UPDATE workflow_logs
        SET
            source_filename = NULL,
            source_content_type = NULL,
            source_size_bytes = 0,
            source_file_blob = '\\x'::bytea
        WHERE id = %s
          AND workflow = 'user_file_status'
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(query, (int(log_id),))
            updated = cur.rowcount
        conn.commit()
    return updated > 0
