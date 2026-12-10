# HTTP API

`openapi.json` is generated from the FastAPI app by `make openapi` and checked in CI (`scripts/export_openapi.py --check`),
so every change to a route or model shows up in review as a diff of this file. A running instance serves the same
schema at `/openapi.json` and interactive docs at `/docs`.

Versioning: the schema `info.version` equals the package version in `pyproject.toml`. Breaking changes to a route
bump the minor version before 1.0 and the major version after; see `docs/planning/RELEASE_PLAN.md`.

| Route | Purpose |
|---|---|
| `GET /` | Minimal web UI |
| `GET /healthz` | Liveness, unauthenticated |
| `GET /profiles` | Scoring profiles available on this deployment |
| `GET /profiles/{id}/requested-documents` | The documents to ask a client for under that profile: id, title, area and what each should contain (REC-08) |
| `POST /assessments` | Assess a `source_uri` (`gs://`, `s3://`, `gdrive://`; `file://` only inside a folder the operator listed in `READINESS_API_FILE_ROOTS`, none by default) |
| `POST /assessments/upload` | Assess uploaded files |
| `POST /jobs`, `POST /jobs/upload` | Same, but in the background; returns a job record (202) |
| `GET /jobs/{id}` | Job status: queued, running, done (with `report_id`) or failed (with `error`) |
| `GET /assessments/{id}` | Report as JSON |
| `GET /assessments/{id}/report.md` | Report as Markdown |
| `GET /assessments/{id}/diff/{other}` | What changed from run `other` (the earlier one) to run `id`: overall and per-area scores, every check whose verdict moved with the documents that are evidence now and were not before (and the reverse), each marked added, removed, changed or same, plus the documents added, removed or changed between the runs. `comparable` is false, with the reasons in `caveats`, when the runs differ in profile, profile version, tool version or judge. `?format=md` returns Markdown. Names, statuses and numbers only (API-08) |
| `GET /assessments/{id}/report.pdf` | Report as PDF (`application/pdf`, `Content-Disposition: attachment`); rendered on demand from the stored JSON, never stored. 501 with an install hint when the deployment lacks the `pdf` extra |

All routes except `/` and `/healthz` require a bearer token unless `READINESS_AUTH_DISABLED=true` (local use only).

Tenancy: `READINESS_TENANT_TOKENS` is a JSON map `{"<tenant-id>": "<token>"}`; the token a caller presents decides
its tenant, and every report, job and workspace folder is stored under `<tenant-id>/`, so one tenant can never read
another's report (a wrong-tenant id returns 404). `READINESS_API_TOKEN` is the single-tenant form and maps to
`READINESS_TENANT_ID`. Generate tokens with `openssl rand -hex 32` and store the map as a secret
(`READINESS_TENANT_TOKENS` in Secret Manager; set `tenant_tokens_secret = true` in tfvars to mount it).

Sources a request may name (GRD-10): a token identifies a tenant, not the server. A request body can never point the
pipeline at a path on the server (403) unless the operator mounted a document share and listed it in
`READINESS_API_FILE_ROOTS` (JSON list); the deployment's own uploads and reports buckets are refused as `gs://` or
`s3://` sources; the tool's workspace is never listed or read by any surface. Error responses carry a fixed message
or the error type, never server paths or the text of an unexpected exception.

Engagement terms (GRD-13): every create endpoint and `rerun` accepts `engagement_terms`, the names to replace in
text, document names and prompts for that run, on top of the deployment's own list: a JSON array in the body of
`POST /assessments`, `/jobs` and `/assessments/{id}/rerun`, a repeated form field on the upload endpoints (never
a query parameter, so the names stay out of access logs). At most 500 literal names of at most 120 characters;
the report states how many were in force, never which. They are not stored with a run: send them again on `rerun`.

Async jobs run inside the API process; on Cloud Run the service is deployed with CPU always allocated so a job
finishes after the response. A queue-backed worker for very large packs is a later story.
