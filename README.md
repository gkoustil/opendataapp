# opendataapp MVP

Minimal backend service for municipality uploads:
- Upload CSV or Excel
- Validate/clean basic issues
- Publish dataset + resource to CKAN (`data.gov.gr`)

## 1) Setup

```powershell
cd C:\Users\George\Documents\opendata_folder\opendataapp
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` and set:
- `CKAN_BASE_URL` (staging or production)
- `CKAN_API_TOKEN`
- `CKAN_AUTH_MODE` (`authorization_raw`, `authorization_bearer`, or `x_ckan_api_key`)

## 2) Run API

```powershell
uvicorn app.main:app --reload --port 8000
```

Health check:

```powershell
curl http://127.0.0.1:8000/health
```

Open browser UI:

`http://127.0.0.1:8000/`

## 3) Endpoints

### `POST /validate-file`
`multipart/form-data`
- `file` (CSV or Excel)

Returns cleaning report + preview rows + best-effort `license_detection` (for CSV files).
Column headers are automatically normalized to CKAN/DataStore-safe names (ASCII snake_case, unique).

### `POST /create-package-upload`
`multipart/form-data`
- `file` (CSV or Excel)
- `dataset_slug` (required, unique CKAN name)
- `owner_org` (required, org ID/slug where dataset is created)
- `applicable_legislation` (optional, default `https://eur-lex.europa.eu/eli/dir/2019/1024/oj/eng`)
- `title_el` (required)
- `notes_el` (required)
- `resource_name` (required; if empty, it falls back to `<dataset_slug>.csv`)
- `title_en` (optional)
- `notes_en` (optional)
- `license_id` (optional, default `odc-odbl`)
- `private` (optional, default `false`)

Creates dataset with `package_create`, then uploads a cleaned CSV with `resource_create`.

### `GET /license-options`
Returns merged license options from CKAN:
- `license_list` (dataset-level license IDs)
- `vocabulary_show?id=Licence` (resource-level licence vocabulary)

`POST /create-package-upload` validates `license_id` strictly against these options.

### `POST /update-existing-resource`
`multipart/form-data`
- `file` (CSV or Excel)
- `resource_id` (required)
- `resource_name` (optional)
- `resource_format` (optional, default `CSV`)

Updates an existing CKAN resource file via `resource_update` after cleaning.

## 4) Postman quick test

1. Run `POST /validate-file` with a sample CSV.
2. Run `POST /create-package-upload` for new dataset flow.
3. Run `POST /update-existing-resource` for update flow.
4. Confirm response contains created/updated ids.

Ready Postman files (local API):
- `postman/opendataapp_local_collection.postman_collection.json`
- `postman/opendataapp_local_environment.postman_environment.json`
