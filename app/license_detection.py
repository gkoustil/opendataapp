from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class LicensePattern:
    license_id: str
    label: str
    confidence: str
    regexes: tuple[str, ...]


LICENSE_PATTERNS: tuple[LicensePattern, ...] = (
    LicensePattern(
        license_id="cc-zero",
        label="Creative Commons CC0 1.0",
        confidence="high",
        regexes=(
            r"creativecommons\.org/publicdomain/zero/1\.0",
            r"\bcc0\b",
        ),
    ),
    LicensePattern(
        license_id="cc-by-sa",
        label="Creative Commons Attribution Share-Alike",
        confidence="high",
        regexes=(
            r"creativecommons\.org/licenses/by-sa/[0-9]\.[0-9]",
            r"creative commons attribution[- ]sharealike",
            r"\bcc[- ]by[- ]sa\b",
        ),
    ),
    LicensePattern(
        license_id="cc-by",
        label="Creative Commons Attribution",
        confidence="high",
        regexes=(
            r"creativecommons\.org/licenses/by/[0-9]\.[0-9]",
            r"creative commons attribution",
            r"\bcc[- ]by\b",
        ),
    ),
    LicensePattern(
        license_id="odc-odbl",
        label="Open Data Commons Open Database License",
        confidence="high",
        regexes=(
            r"opendatacommons\.org/licenses/odbl",
            r"\bodbl\b",
            r"open database license",
        ),
    ),
    LicensePattern(
        license_id="odc-by",
        label="Open Data Commons Attribution License",
        confidence="high",
        regexes=(
            r"opendatacommons\.org/licenses/by",
            r"\bodc-by\b",
            r"open data commons attribution",
        ),
    ),
    LicensePattern(
        license_id="uk-ogl",
        label="UK Open Government Licence",
        confidence="high",
        regexes=(
            r"nationalarchives\.gov\.uk/doc/open-government-licence",
            r"open government licence",
            r"\bogl[- ]?v?3\b",
        ),
    ),
)


def _extract_text_for_detection(raw: bytes, filename: str) -> str:
    lowered = (filename or "").lower()
    if not lowered.endswith(".csv"):
        return ""
    # CSV data is text; utf-8-sig handles BOM-clean inputs.
    return raw.decode("utf-8-sig", errors="replace").lower()


def detect_license_from_upload(raw: bytes, filename: str) -> dict:
    text = _extract_text_for_detection(raw, filename)
    if not text:
        return {
            "detected": False,
            "license_id": None,
            "label": None,
            "confidence": "none",
            "reason": "License auto-detection is currently supported for CSV text content.",
        }

    # Quick support for explicit SPDX-style lines in metadata headers.
    spdx = re.search(r"spdx-license-identifier\s*:\s*([a-z0-9\.\-+]+)", text)
    if spdx:
        spdx_id = spdx.group(1).strip()
        return {
            "detected": True,
            "license_id": spdx_id,
            "label": f"SPDX {spdx_id}",
            "confidence": "medium",
            "reason": "Matched SPDX-License-Identifier in file content.",
        }

    for candidate in LICENSE_PATTERNS:
        for pattern in candidate.regexes:
            match = re.search(pattern, text)
            if match:
                matched_text = match.group(0)
                if len(matched_text) > 80:
                    matched_text = matched_text[:77] + "..."
                return {
                    "detected": True,
                    "license_id": candidate.license_id,
                    "label": candidate.label,
                    "confidence": candidate.confidence,
                    "reason": f"Matched pattern '{matched_text}'.",
                }

    return {
        "detected": False,
        "license_id": None,
        "label": None,
        "confidence": "none",
        "reason": "No known license marker found in CSV content. Set license_id manually.",
    }
