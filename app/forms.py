from __future__ import annotations

import os
from dataclasses import dataclass

import requests
from fastapi import Form, HTTPException


def _public_ckan_action_get(action: str, params: dict[str, str] | None = None) -> dict:
    base_url = os.getenv("CKAN_BASE_URL", "https://staging.data.gov.gr").rstrip("/")
    url = f"{base_url}/api/3/action/{action}"
    try:
        response = requests.get(url, params=params or {}, timeout=30)
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"Failed to read CKAN action '{action}': {exc}") from exc
    if payload.get("success") is not True:
        raise HTTPException(
            status_code=502,
            detail=f"CKAN action '{action}' returned failure: {payload.get('error')}",
        )
    return payload


def get_license_options() -> list[dict[str, str]]:
    dataset_payload = _public_ckan_action_get("license_list")
    vocabulary_payload = _public_ckan_action_get(
        "vocabulary_show",
        params={"id": "Licence"},
    )

    dataset_entries = dataset_payload.get("result", [])
    vocabulary_entries = (vocabulary_payload.get("result") or {}).get("tags", [])

    options: list[dict[str, str]] = []
    seen_values: set[str] = set()

    for item in dataset_entries:
        value = str(item.get("id", "")).strip()
        if not value or value in seen_values:
            continue
        title = str(item.get("title", "")).strip()
        options.append(
            {
                "value": value,
                "label": title or value,
                "source": "dataset_license_list",
            }
        )
        seen_values.add(value)

    for item in vocabulary_entries:
        value = str(item.get("name", "")).strip()
        if not value or value in seen_values:
            continue
        display_name = str(item.get("display_name", "")).strip()
        options.append(
            {
                "value": value,
                "label": display_name or value,
                "source": "resource_licence_vocabulary",
            }
        )
        seen_values.add(value)

    options.sort(key=lambda opt: (opt["value"].lower(), opt["label"].lower()))
    return options


def validate_license_id(license_id: str) -> str:
    normalized = license_id.strip()
    allowed_values = {option["value"] for option in get_license_options()}
    if normalized not in allowed_values:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid license_id '{normalized}'. Use one of /license-options values.",
        )
    return normalized


def get_service_unit_options() -> list[dict[str, str]]:
    values = [
        "Διεύθυνση Παιδείας, Νεολαίας, Δια Βίου Μάθησης και Απασχόλησης",
        "Διεύθυνση Προσχολικής Αγωγής",
        "Διεύθυνση Κοινωνικής Πολιτικής και Δημόσιας Υγείας",
        "Διεύθυνση Πολιτισμού και Αθλητισμού",
        "Διεύθυνση Δημοτικής Αστυνομίας",
        "Διεύθυνση τεχνικών υπηρεσιών",
        "Διεύθυνση διοικητικών υπηρεσιών",
        "Διεύθυνση οικονομικών υπηρεσιών",
        "Διεύθυνση κέντρων εξυπηρέτησης του πολίτη",
        "Διεύθυνση Προγραμματισμού, Οργάνωσης και Πληροφορικής",
        "Διεύθυνση Πολεοδομίας",
        "Διεύθυνση Ανακύκλωσης Καθαριοτήτας και Περιβάλλοντος (ΔΑΚΠ)",
        "Αυτοτελές Τμήμα Δημοτικών Κοιμητηρίων",
        "Αυτοτελές Γραφείο Επικοινωνίας και Δημοσίων Σχέσεων",
        "Αυτοτελές Τμήμα Πολιτικής Προστασίας",
        "Αυτοτελές Τμήμα Εσωτερικού Ελέγχου",
        "Αυτοτελές Γραφείο Καθημερινότητας του Πολίτη",
        "Αυτοτελές Τμήμα Ενεργειακού Σχεδιασμού",
        "Αυτοτελές Τμήμα Τουριστικής Προβολής και Ανάπτυξης",
    ]
    return [{"value": item, "label": item} for item in values]


@dataclass
class CreatePackageUploadForm:
    service_unit: str
    dataset_slug: str
    owner_org: str
    applicable_legislation: str
    dataset_type: str
    title_el: str
    notes_el: str
    resource_name: str
    title_en: str
    notes_en: str
    license_id: str
    private: bool

    @classmethod
    def as_form(
        cls,
        service_unit: str = Form(""),
        dataset_slug: str = Form(...),
        owner_org: str = Form(...),
        applicable_legislation: str = Form("https://eur-lex.europa.eu/eli/dir/2019/1024/oj/eng"),
        dataset_type: str = Form(""),
        title_el: str = Form(...),
        notes_el: str = Form(...),
        resource_name: str = Form(...),
        title_en: str = Form(""),
        notes_en: str = Form(""),
        license_id: str = Form("odc-odbl"),
        private: bool = Form(False),
    ) -> "CreatePackageUploadForm":
        validated_license_id = validate_license_id(license_id)
        return cls(
            service_unit=service_unit.strip(),
            dataset_slug=dataset_slug.strip(),
            owner_org=owner_org.strip(),
            applicable_legislation=applicable_legislation.strip(),
            dataset_type=dataset_type.strip(),
            title_el=title_el.strip(),
            notes_el=notes_el.strip(),
            resource_name=resource_name.strip(),
            title_en=title_en.strip(),
            notes_en=notes_en.strip(),
            license_id=validated_license_id,
            private=private,
        )
