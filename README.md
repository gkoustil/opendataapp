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

Returns cleaning report + preview rows.

### `POST /publish-file`
`multipart/form-data`
- `file` (CSV or Excel)
- `dataset_slug` (required, unique CKAN name)
- `dataset_title` (required)
- `owner_org` (required, org ID/slug where dataset is created)
- `dataset_notes` (optional)
- `license_id` (optional, default `cc-by`)
- `resource_name` (optional)
- `resource_format` (optional, default `CSV`)
- `private` (optional, default `false`)
- Optional metadata profile fields:
  - `title_el`, `title_en`, `notes_el`, `notes_en`
  - `tag_string`
  - `theme_csv`, `access_rights`, `frequency`
  - `dcat_type_csv`, `language_options_csv`, `hvd_category_csv`, `applicable_legislation_csv`
  - `contact_name`, `contact_email`, `contact_uri`, `contact_url`
  - `publisher_name`, `publisher_email`, `publisher_uri`, `publisher_url`, `publisher_identifier`, `publisher_type`

Creates dataset with `package_create`, then uploads a cleaned CSV with `resource_create`.

## 4) Postman quick test

1. Run `POST /validate-file` with a sample CSV.
2. Run `POST /publish-file` with same file and metadata.
3. Confirm response has `dataset.id` and `resource.id`.

Ready Postman files (local API):
- `postman/opendataapp_local_collection.postman_collection.json`
- `postman/opendataapp_local_environment.postman_environment.json`
