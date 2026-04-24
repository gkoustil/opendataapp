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
                    is_superadmin BOOLEAN NOT NULL DEFAULT FALSE,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE
                )
                """
            )
            # Backwards-compatible migration for previously created app_users with email.
            cur.execute(
                """
                DO $$
                BEGIN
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
        SELECT id, created_at, username, password_hash, is_superadmin, is_active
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
        "is_superadmin": row[4],
        "is_active": row[5],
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
            is_superadmin,
            is_active
        )
        VALUES (%s, %s, %s, %s, %s)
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
        SET password_hash = %s
        WHERE username = %s
    """
    with connect(_db_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(query, (new_password_hash, username.strip()))
            updated = cur.rowcount
        conn.commit()
    return updated > 0
