from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class HealthResponse(BaseModel):
    status: str


class LicenseOptionModel(BaseModel):
    value: str
    label: str
    source: str | None = None


class LicenseOptionsResponse(BaseModel):
    count: int
    options: list[LicenseOptionModel]


class CkanUserModel(BaseModel):
    id: str | None = None
    name: str | None = None
    email: str | None = None


class CkanOrganizationModel(BaseModel):
    id: str | None = None
    name: str | None = None
    title: str | None = None


class DebugCkanAuthResponse(BaseModel):
    base_url: str
    auth_mode: str
    token_fingerprint: str
    user: CkanUserModel | None = None
    user_check_error: str | None = None
    create_dataset_orgs: list[CkanOrganizationModel] | None = None
    org_check_error: str | None = None
    error: str | None = None


class CleaningReportModel(BaseModel):
    rows_in: int
    rows_out: int
    empty_rows_removed: int
    duplicate_rows_removed: int
    columns: list[str]
    original_columns: list[str]


class LicenseDetectionModel(BaseModel):
    model_config = ConfigDict(extra="allow")

    detected: bool
    license_id: str | None = None
    label: str | None = None
    confidence: str | None = None
    reason: str | None = None


class ValidateFileResponse(BaseModel):
    source_filename: str | None
    output_format: str
    report: CleaningReportModel
    preview: list[dict[str, Any]]
    license_detection: LicenseDetectionModel


class DatasetSummaryModel(BaseModel):
    id: str | None = None
    name: str | None = None
    title: str | None = None


class ResourceSummaryModel(BaseModel):
    id: str | None = None
    name: str | None = None
    format: str | None = None
    url: str | None = None
    package_id: str | None = None


class CreatePackageUploadResponse(BaseModel):
    workflow: str
    source_filename: str | None
    output_format: str
    dataset: DatasetSummaryModel
    resource: ResourceSummaryModel
    cleaning_report: CleaningReportModel


class AddResourceToPackageResponse(BaseModel):
    workflow: str
    source_filename: str | None
    output_format: str
    resource: ResourceSummaryModel
    cleaning_report: CleaningReportModel


class UpdateExistingResourceResponse(BaseModel):
    workflow: str
    source_filename: str | None
    output_format: str
    resource: ResourceSummaryModel
    cleaning_report: CleaningReportModel
