from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import requests


class CKANClient:
    def __init__(
        self,
        base_url: str,
        api_token: str,
        timeout_seconds: int = 60,
        auth_mode: str = "authorization_raw",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_token = api_token
        self.timeout_seconds = timeout_seconds
        self.auth_mode = auth_mode
        self.session = requests.Session()
        self.session.headers.update(_build_auth_headers(self.api_token, self.auth_mode))

    def _action_url(self, action: str) -> str:
        return f"{self.base_url}/api/3/action/{action}"

    def _assert_success(self, payload: dict[str, Any], action: str) -> None:
        if payload.get("success") is True:
            return
        err = payload.get("error")
        raise RuntimeError(f"CKAN action '{action}' failed: {err}")

    def _post_action(self, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        response = self.session.post(
            self._action_url(action),
            json=payload or {},
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        return response.json()

    def package_create(
        self,
        name: str,
        title: str,
        owner_org: str,
        notes: str,
        license_id: str = "odc-odbl",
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

        data = self._post_action("package_create", payload)
        self._assert_success(data, "package_create")
        return data["result"]

    def resource_create(
        self, package_id: str, resource_name: str, resource_format: str, upload_path: Path
    ) -> dict[str, Any]:
        translated_name = {"el": resource_name, "en": resource_name}
        translated_description = {"el": "", "en": ""}
        with upload_path.open("rb") as fh:
            files = {"upload": (upload_path.name, fh, "text/csv")}
            form = {
                "package_id": package_id,
                "name": resource_name,
                # Compatibility fields for CKAN instances/extensions that map
                # resource title under different form keys.
                "title": resource_name,
                "resource_name": resource_name,
                "name_translated": json.dumps(translated_name, ensure_ascii=False),
                "description_translated": json.dumps(translated_description, ensure_ascii=False),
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
        result = data["result"]

        # Some CKAN deployments populate only title and leave name empty on
        # multipart create. Force metadata patch to keep a visible resource name.
        if result.get("id"):
            try:
                patched = self.resource_patch(
                    resource_id=result["id"],
                    resource_name=resource_name,
                    resource_format=resource_format,
                )
                if (patched.get("name") or "").strip():
                    return patched
            except Exception:
                # Keep original result if patch is not supported by this CKAN.
                pass

        return result

    def resource_update(
        self,
        resource_id: str,
        upload_path: Path,
        resource_name: str | None = None,
        resource_format: str | None = None,
    ) -> dict[str, Any]:
        existing_name: str | None = None
        if not resource_name:
            try:
                existing = self.resource_show(resource_id)
                existing_name = (
                    str(existing.get("name") or existing.get("title") or "").strip() or None
                )
            except Exception:
                existing_name = None
        resolved_name = (resource_name or existing_name or "").strip() or None

        with upload_path.open("rb") as fh:
            files = {"upload": (upload_path.name, fh, "text/csv")}
            form: dict[str, Any] = {"id": resource_id}
            if resolved_name:
                form["name"] = resolved_name
                form["title"] = resolved_name
                form["resource_name"] = resolved_name
                form["name_translated"] = json.dumps(
                    {"el": resolved_name, "en": resolved_name}, ensure_ascii=False
                )
                form["description_translated"] = json.dumps({"el": "", "en": ""}, ensure_ascii=False)
            if resource_format:
                form["format"] = resource_format
            response = self.session.post(
                self._action_url("resource_update"),
                data=form,
                files=files,
                timeout=self.timeout_seconds,
            )

        response.raise_for_status()
        data = response.json()
        self._assert_success(data, "resource_update")
        result = data["result"]

        # Some CKAN deployments drop resource name on multipart update.
        # Re-apply it if we resolved one.
        if resolved_name and not str(result.get("name") or "").strip():
            try:
                patched = self.resource_patch(
                    resource_id=resource_id,
                    resource_name=resolved_name,
                    resource_format=resource_format,
                )
                if str(patched.get("name") or "").strip():
                    return patched
            except Exception:
                pass

        return result

    def resource_show(self, resource_id: str) -> dict[str, Any]:
        data = self._post_action("resource_show", {"id": resource_id})
        self._assert_success(data, "resource_show")
        return data["result"]

    def resource_patch(
        self,
        resource_id: str,
        resource_name: str | None = None,
        resource_format: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"id": resource_id}
        if resource_name:
            payload["name"] = resource_name
            payload["title"] = resource_name
            payload["resource_name"] = resource_name
            payload["name_translated"] = {"el": resource_name, "en": resource_name}
            payload["description_translated"] = {"el": "", "en": ""}
        if resource_format:
            payload["format"] = resource_format
        data = self._post_action("resource_patch", payload)
        self._assert_success(data, "resource_patch")
        return data["result"]

    def user_show_me(self) -> dict[str, Any]:
        data = self._post_action("user_show", {"id": "me"})
        self._assert_success(data, "user_show")
        return data["result"]

    def organization_list_for_user(self, permission: str = "create_dataset") -> list[dict[str, Any]]:
        data = self._post_action(
            "organization_list_for_user",
            {"permission": permission, "all_fields": True},
        )
        self._assert_success(data, "organization_list_for_user")
        return data["result"]


def build_ckan_client() -> CKANClient:
    base_url = os.getenv("CKAN_BASE_URL", "https://staging.data.gov.gr")
    token = os.getenv("CKAN_API_TOKEN", "")
    if not token:
        raise RuntimeError("Missing CKAN_API_TOKEN in environment.")
    timeout = int(os.getenv("CKAN_TIMEOUT_SECONDS", "60"))
    auth_mode = os.getenv("CKAN_AUTH_MODE", "authorization_raw").strip().lower()
    return CKANClient(
        base_url=base_url,
        api_token=token,
        timeout_seconds=timeout,
        auth_mode=auth_mode,
    )


def _build_auth_headers(token: str, mode: str) -> dict[str, str]:
    t = token.strip()
    m = mode.strip().lower()

    if m == "authorization_bearer":
        if t.lower().startswith("bearer "):
            return {"Authorization": t}
        return {"Authorization": f"Bearer {t}"}
    if m == "x_ckan_api_key":
        return {"X-CKAN-API-Key": t}

    # Default: pass token exactly as Authorization header value.
    return {"Authorization": t}
