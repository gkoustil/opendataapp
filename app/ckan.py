from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import requests


class CKANClient:
    def __init__(self, base_url: str, api_token: str, timeout_seconds: int = 60) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_token = api_token
        self.timeout_seconds = timeout_seconds
        self.session = requests.Session()
        self.session.headers.update({"Authorization": self.api_token})

    def _action_url(self, action: str) -> str:
        return f"{self.base_url}/api/3/action/{action}"

    def _assert_success(self, payload: dict[str, Any], action: str) -> None:
        if payload.get("success") is True:
            return
        err = payload.get("error")
        raise RuntimeError(f"CKAN action '{action}' failed: {err}")

    def package_create(
        self,
        name: str,
        title: str,
        owner_org: str,
        notes: str,
        license_id: str = "cc-by",
        tags: list[dict[str, str]] | None = None,
        private: bool = False,
        extra_fields: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": name,
            "title": title,
            "owner_org": owner_org,
            "notes": notes,
            "license_id": license_id,
            "private": private,
        }
        if tags:
            payload["tags"] = tags
        if extra_fields:
            payload.update(extra_fields)

        response = self.session.post(
            self._action_url("package_create"),
            json=payload,
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        data = response.json()
        self._assert_success(data, "package_create")
        return data["result"]

    def resource_create(
        self, package_id: str, resource_name: str, resource_format: str, upload_path: Path
    ) -> dict[str, Any]:
        with upload_path.open("rb") as fh:
            files = {"upload": (upload_path.name, fh, "text/csv")}
            form = {
                "package_id": package_id,
                "name": resource_name,
                "format": resource_format,
            }
            response = self.session.post(
                self._action_url("resource_create"),
                data=form,
                files=files,
                timeout=self.timeout_seconds,
            )

        response.raise_for_status()
        data = response.json()
        self._assert_success(data, "resource_create")
        return data["result"]


def build_ckan_client() -> CKANClient:
    base_url = os.getenv("CKAN_BASE_URL", "https://staging.data.gov.gr")
    token = os.getenv("CKAN_API_TOKEN", "")
    if not token:
        raise RuntimeError("Missing CKAN_API_TOKEN in environment.")
    timeout = int(os.getenv("CKAN_TIMEOUT_SECONDS", "60"))
    return CKANClient(base_url=base_url, api_token=token, timeout_seconds=timeout)
