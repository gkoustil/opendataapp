from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass(slots=True)
class WorkflowLog:
    workflow: str
    source_filename: str | None
    source_content_type: str | None
    source_size_bytes: int
    source_file_blob: bytes
    output_format: str
    dataset_slug: str | None = None
    owner_org: str | None = None
    applicable_legislation: str | None = None
    title_el: str | None = None
    title_en: str | None = None
    notes_el: str | None = None
    notes_en: str | None = None
    dataset_type: str | None = None
    license_id: str | None = None
    package_id: str | None = None
    resource_id: str | None = None
    resource_name: str | None = None
    cleaning_report: dict[str, Any] | None = None
    response_payload: dict[str, Any] | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(slots=True)
class AppUser:
    username: str
    password_hash: str
    email: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    owner_org: str | None = None
    must_change_password: bool = False
    is_superadmin: bool = False
    is_active: bool = True
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
