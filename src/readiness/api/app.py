"""HTTP API. Designed to sit behind Cloud Run IAM / an API gateway; bearer tokens are a second layer that
also decide the tenant every report is stored under.

GET  /                       minimal web UI
GET  /healthz
GET  /profiles
GET  /profiles/{id}/requested-documents   the documents to ask a client for under that profile (REC-08)
POST /assessments            assess a source_uri synchronously -> report
POST /assessments/upload     assess uploaded files synchronously -> report
    `share_safe=true` (body field or query parameter; also on /jobs and /jobs/upload) renders a report fit to
    leave the tenant: mask redaction, no snippets, opaque document labels (GRD-09).
    `engagement_terms` (JSON body field, or a repeated form field on the upload endpoints; never a query
    parameter) lists names to replace in text, document names and prompts for that run (GRD-13).
POST /jobs                   assess a source_uri in the background -> job record
POST /jobs/upload            upload files, assess in the background -> job record
GET  /jobs/{job_id}          job record (queued | running | done | failed)
GET  /assessments/{id}       report JSON        (tenant-scoped)
GET  /assessments/{id}/report.md               (tenant-scoped)
GET  /assessments/{id}/report.pdf              (tenant-scoped; rendered on demand, needs the `pdf` extra)
GET  /assessments/{id}/diff/{other}            what changed since run `other`: verdicts and the documents behind them
POST /assessments/{id}/answers   store answers to the report's discovery questions (AGT-03)
POST /assessments/{id}/rerun     re-assess the same source with the tenant's answers included

Questionnaire round trip: every create endpoint takes `include_answers` (default false) to also score the
answers stored for the tenant; `rerun` is the shortcut when the original source still exists. Answers are
kept in the reports store under `<tenant>/answers/` and mirrored into the pipeline workspace before a run.

Tenancy: `READINESS_TENANT_TOKENS` (JSON map tenant -> token) gives each client its own token; a request's
tenant is derived from the token it presents and every key it can read or write is prefixed with that tenant.
`READINESS_API_TOKEN` remains as a single-tenant token mapped to `READINESS_TENANT_ID`."""

from __future__ import annotations

import json
import re
import secrets
import tempfile
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from readiness import __version__
from readiness.adapters.registry import make_blob_store
from readiness.config import Settings, get_settings
from readiness.guardrails.terms import MAX_TERM_CHARS, EngagementTermsError
from readiness.models import AssessmentReport
from readiness.ports import BlobStore
from readiness.questionnaire import (
    QuestionnaireAnswer,
    QuestionnaireAnswers,
    answers_dir,
    store_answers,
    validate_run_id,
)
from readiness.recommend.checklist import expected_for, load_requested_documents
from readiness.report.diff import diff_reports, render_diff
from readiness.report.pdf import PdfExportUnavailableError, render_pdf
from readiness.scoring.profiles import list_profiles, load_profile

app = FastAPI(title="Network & Cloud Readiness Assessor", version=__version__)
STATIC = Path(__file__).resolve().parent / "static"


def settings_dep() -> Settings:
    return get_settings()


@dataclass(frozen=True)
class Principal:
    tenant_id: str


def auth(
    authorization: Annotated[str | None, Header()] = None, settings: Settings = Depends(settings_dep)
) -> Principal:
    """Resolve the caller's tenant from its bearer token. Constant-time comparisons; no token is ever logged."""
    if settings.auth_disabled:
        return Principal(settings.tenant_id)
    if not settings.api_token and not settings.tenant_tokens:
        raise HTTPException(503, "API disabled: no READINESS_API_TOKEN or READINESS_TENANT_TOKENS configured")
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not token:
        raise HTTPException(401, "invalid token")
    matched: str | None = None
    for tenant, expected in settings.tenant_tokens.items():  # compare against every token: no early exit
        if expected and secrets.compare_digest(token, expected):
            matched = tenant
    if settings.api_token and secrets.compare_digest(token, settings.api_token):
        matched = matched or settings.tenant_id
    if matched is None:
        raise HTTPException(401, "invalid token")
    return Principal(matched)


def _tenant_settings(settings: Settings, principal: Principal, **overrides: object) -> Settings:
    return settings.model_copy(update={"tenant_id": principal.tenant_id, **overrides})


# Engagement terms a request may carry (GRD-13): literal names only, bounded. Patterns are operator-only (file).
_MAX_REQUEST_TERMS = 500
RequestTerms = Annotated[list[Annotated[str, Field(max_length=MAX_TERM_CHARS)]], Field(max_length=_MAX_REQUEST_TERMS)]


class AssessRequest(BaseModel):
    source_uri: str
    profile: str = "default"
    include_evidence_snippets: bool = False
    # Names to replace in text, document names and prompts for this run, on top of the deployment's own list.
    engagement_terms: RequestTerms = []
    # Share-safe report (GRD-09): mask redaction, no snippets, opaque document labels. For reports leaving the tenant.
    share_safe: bool = False
    include_answers: bool = False  # also score the tenant's stored questionnaire answers (AGT-03)


class AnswersRequest(BaseModel):
    answers: list[QuestionnaireAnswer] = Field(min_length=1, max_length=500)


class RerunRequest(BaseModel):
    profile: str | None = None  # default: the profile of the run being re-run
    include_evidence_snippets: bool = False
    engagement_terms: RequestTerms = []  # not stored with a run (they are the names being hidden): send them again


class JobRecord(BaseModel):
    id: str
    tenant_id: str
    status: str  # queued | running | done | failed
    profile: str
    created_at: datetime
    updated_at: datetime
    report_id: str | None = None
    error: str | None = None


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def ui() -> str:
    """Minimal single-page UI (upload documents, see scores and the report). No data is kept client-side
    except the API token in sessionStorage; the page calls the same authenticated endpoints as any client."""
    return (STATIC / "index.html").read_text()


@app.get("/healthz")
def healthz():
    return {"status": "ok", "version": __version__}


@app.get("/profiles", dependencies=[Depends(auth)])
def profiles(settings: Settings = Depends(settings_dep)):
    return [p.model_dump() for p in list_profiles(settings.config_dir)]


@app.get("/profiles/{profile_id}/requested-documents", dependencies=[Depends(auth)])
def requested_documents(profile_id: str, settings: Settings = Depends(settings_dep)):
    """The documents a client is asked for under this profile (REC-08): what to request before an assessment."""
    try:
        profile = load_profile(settings.config_dir, profile_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "unknown profile") from exc
    expected = expected_for(profile, load_requested_documents(settings.config_dir))
    return [d.model_dump(include={"id", "title", "area", "contains"}) for d in expected]


# ---------------------------------------------------------------------------
# Assessment execution and storage (tenant-prefixed keys)
# ---------------------------------------------------------------------------
def _store_report(store: BlobStore, report: AssessmentReport, md: str) -> None:
    key = f"{report.tenant_id}/{report.id}"
    store.put(f"{key}/report.json", report.model_dump_json(indent=1).encode(), "application/json")
    store.put(f"{key}/report.md", md.encode(), "text/markdown")


def _run(
    source_uri: str,
    profile: str,
    snippets: bool,
    settings: Settings,
    share_safe: bool = False,
    include_answers: bool = False,
    engagement_terms: Sequence[str] = (),
) -> AssessmentReport:
    from readiness.pipeline import run_assessment

    s = settings.model_copy(
        update={
            "include_evidence_snippets": snippets,
            "share_safe": share_safe,
            "include_answers": include_answers,
            "engagement_terms": [*settings.engagement_terms, *_request_terms(engagement_terms)],
        }
    )
    store = make_blob_store(s, "reports")
    if include_answers:
        _sync_answers(store, s)
    report, md = run_assessment(source_uri, s, profile)
    _store_report(store, report, md)
    return report


# ---------------------------------------------------------------------------
# Questionnaire answers (AGT-03). The pipeline reads them from `<workspace>/<tenant>/answers/`; the reports
# store keeps the durable copy under `<tenant>/answers/` so a re-run on another instance (Cloud Run) still
# sees them, and so `readiness tenant purge` covers them.
# ---------------------------------------------------------------------------
def _answers_prefix(tenant_id: str) -> str:
    return f"{tenant_id}/answers/"


def _sync_answers(store: BlobStore, settings: Settings) -> None:
    """Mirror the tenant's stored answers from the reports store into the pipeline workspace."""
    folder = answers_dir(settings)
    prefix = _answers_prefix(settings.tenant_id)
    for key in store.list(prefix):
        name = Path(key.removeprefix(prefix)).name
        if name.endswith(".md") and not (folder / name).exists():
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(store.get(key))


def _load_report(store: BlobStore, tenant_id: str, run_id: str) -> dict:
    key = f"{tenant_id}/{run_id}/report.json"
    if not store.exists(key):
        raise HTTPException(404, "unknown assessment")
    return json.loads(store.get(key))


def _error_text(exc: Exception) -> str:
    """What a caller is told about a failed run. Never the exception text of an unexpected error: it can carry
    server paths, bucket names or the runtime identity (GRD-10). The error type is enough to ask support."""
    if isinstance(exc, HTTPException):
        return str(exc.detail)
    if isinstance(exc, EngagementTermsError):
        return str(exc)
    if isinstance(exc, PermissionError):
        return str(exc)  # raised by our own guards with a fixed message
    if isinstance(exc, FileNotFoundError):
        return "source or profile not found"
    return f"assessment failed ({type(exc).__name__})"


def _request_terms(terms: Sequence[str]) -> list[str]:
    """Bounds for terms that arrive as form fields (the JSON bodies are bounded by their model)."""
    if len(terms) > _MAX_REQUEST_TERMS or any(len(t) > MAX_TERM_CHARS for t in terms):
        raise HTTPException(
            422, f"at most {_MAX_REQUEST_TERMS} engagement terms of at most {MAX_TERM_CHARS} characters each"
        )
    return [t for t in terms if t.strip()]


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, EngagementTermsError):
        return HTTPException(400, str(exc))  # fixed messages; never repeats a term
    if isinstance(exc, PermissionError):
        return HTTPException(403, _error_text(exc))
    if isinstance(exc, FileNotFoundError):
        return HTTPException(404, _error_text(exc))
    return HTTPException(500, _error_text(exc))


def _check_request_source(source_uri: str, settings: Settings) -> None:
    """GRD-10: what a request body may name as a source. The caller holds a tenant token, not the server.

    * `file`: only inside a folder the operator listed in `READINESS_API_FILE_ROOTS` (none by default), so a
      request can never point the pipeline at a server path such as another tenant's workspace. Uploads do not
      pass through here: their temporary folder is created by the API itself.
    * `gs` / `s3`: never the deployment's own uploads or reports bucket, where every tenant's data lives.
    The registry adds the scheme allow-list and refuses the workspace for every surface."""
    scheme, _, rest = source_uri.partition("://")
    if not rest:  # bare path
        scheme, rest = "file", source_uri
    if scheme == "file":
        path = Path(rest).expanduser().resolve()
        roots = [Path(r).expanduser().resolve() for r in settings.api_file_roots]
        if not any(path == r or r in path.parents for r in roots):
            raise HTTPException(
                403,
                "file sources are not accepted by this API: upload the documents, or use a gs://, s3:// or "
                "gdrive:// source the client shared",
            )
    elif scheme in ("gs", "s3"):
        bucket = rest.partition("/")[0]
        own = {
            settings.gcs_bucket_uploads,
            settings.gcs_bucket_reports,
            settings.s3_bucket_uploads,
            settings.s3_bucket_reports,
        } - {""}
        if bucket in own:
            raise HTTPException(403, "this bucket holds the deployment's own data and cannot be a source")


def _tenant_key(tenant_id: str, run_id: str, name: str) -> str:
    """Storage key of a tenant's run artefact. 404 on anything that is not a plain run id."""
    try:
        return f"{tenant_id}/{validate_run_id(run_id)}/{name}"
    except ValueError as exc:
        raise HTTPException(404, "unknown assessment") from exc


def _save_uploads(files: list[UploadFile], root: Path, settings: Settings) -> None:
    for f in files:
        name = Path(f.filename or "upload").name  # strip any path components
        data = f.file.read(settings.max_doc_bytes + 1)
        if len(data) > settings.max_doc_bytes:
            raise HTTPException(413, f"{name} exceeds READINESS_MAX_DOC_BYTES")
        (root / name).write_bytes(data)


@app.post("/assessments", dependencies=[Depends(auth)])
def create_from_uri(
    req: AssessRequest, principal: Principal = Depends(auth), settings: Settings = Depends(settings_dep)
):
    _check_request_source(req.source_uri, settings)
    try:
        report = _run(
            req.source_uri,
            req.profile,
            req.include_evidence_snippets,
            _tenant_settings(settings, principal),
            req.share_safe,
            req.include_answers,
            req.engagement_terms,
        )
    except Exception as exc:  # noqa: BLE001 - mapped to an HTTP status
        raise _http_error(exc) from exc
    return report.model_dump(mode="json")


@app.post("/assessments/upload")
def create_from_upload(
    files: list[UploadFile] = File(...),
    profile: str = "default",
    share_safe: bool = False,
    include_answers: bool = False,
    # A form field, not a query parameter: these are the client's names and must not end up in access logs.
    engagement_terms: list[str] = Form(default_factory=list),
    principal: Principal = Depends(auth),
    settings: Settings = Depends(settings_dep),
):
    with tempfile.TemporaryDirectory(prefix="readiness-upload-") as tmp:
        root = Path(tmp)
        _save_uploads(files, root, settings)
        try:
            report = _run(
                f"file://{root}",
                profile,
                False,
                _tenant_settings(settings, principal),
                share_safe,
                include_answers,
                engagement_terms,
            )
        except Exception as exc:  # noqa: BLE001
            raise _http_error(exc) from exc
    return report.model_dump(mode="json")


@app.post("/assessments/{run_id}/answers")
def submit_answers(
    run_id: str, req: AnswersRequest, principal: Principal = Depends(auth), settings: Settings = Depends(settings_dep)
):
    """Store the client's answers to the discovery questions of `run_id` as a document of the tenant.

    Returns the stored document id and counts, never the answer text. Score the answers with
    `POST /assessments/{run_id}/rerun`, or with any create endpoint and `include_answers=true`."""
    s = _tenant_settings(settings, principal)
    store = make_blob_store(s, "reports")
    try:
        run_id = validate_run_id(run_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    _load_report(store, principal.tenant_id, run_id)  # 404 unless the run belongs to this tenant
    try:
        stored = store_answers(QuestionnaireAnswers(run_id=run_id, answers=req.answers), s)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    store.put(
        _answers_prefix(principal.tenant_id) + stored.document_name, Path(stored.path).read_bytes(), "text/markdown"
    )
    return stored.model_dump(exclude={"path"})


@app.post("/assessments/{run_id}/rerun")
def rerun(
    run_id: str,
    req: RerunRequest | None = None,
    principal: Principal = Depends(auth),
    settings: Settings = Depends(settings_dep),
):
    """Re-assess the source of `run_id` with the tenant's stored answers included. 409 when the original
    source is gone (uploads are deleted after the request): upload again with `include_answers=true`."""
    s = _tenant_settings(settings, principal)
    store = make_blob_store(s, "reports")
    try:
        run_id = validate_run_id(run_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    previous = _load_report(store, principal.tenant_id, run_id)
    source_uri = str(previous.get("extra", {}).get("source_uri") or "")
    if not source_uri:
        raise HTTPException(409, f"run {run_id} did not record its source; re-run it with include_answers=true")
    scheme, _, rest = source_uri.partition("://")
    if not rest or scheme == "file":
        if not Path(rest or source_uri).is_dir():
            raise HTTPException(
                409,
                f"the documents of run {run_id} are no longer available (uploads are deleted after the request); "
                "upload them again with include_answers=true",
            )
    _check_request_source(source_uri, settings)
    req = req or RerunRequest()
    try:
        report = _run(
            source_uri,
            req.profile or previous["profile"],
            req.include_evidence_snippets,
            s,
            include_answers=True,
            engagement_terms=req.engagement_terms,
        )
    except Exception as exc:  # noqa: BLE001
        raise _http_error(exc) from exc
    return report.model_dump(mode="json")


# ---------------------------------------------------------------------------
# Async jobs. The job record lives in the reports store under <tenant>/jobs/<id>.json; the work runs in a
# background task of the same process. On Cloud Run this needs CPU allocated after the response
# (`--no-cpu-throttling`, set by the pipeline and Terraform); a queue-backed worker is tracker API-06 follow-up.
# ---------------------------------------------------------------------------
_JOB_ID_RE = re.compile(r"^[0-9a-f]{12}$")


def _job_key(tenant_id: str, job_id: str) -> str:
    return f"{tenant_id}/jobs/{job_id}.json"


def _write_job(store: BlobStore, job: JobRecord) -> None:
    job.updated_at = datetime.now(UTC)
    store.put(_job_key(job.tenant_id, job.id), job.model_dump_json(indent=1).encode(), "application/json")


def _execute_job(
    job: JobRecord,
    source_uri: str,
    snippets: bool,
    settings: Settings,
    cleanup: Path | None,
    share_safe: bool = False,
    include_answers: bool = False,
    engagement_terms: Sequence[str] = (),
) -> None:
    store = make_blob_store(settings, "reports")
    job.status = "running"
    _write_job(store, job)
    try:
        report = _run(source_uri, job.profile, snippets, settings, share_safe, include_answers, engagement_terms)
        job.status, job.report_id = "done", report.id
    except Exception as exc:  # noqa: BLE001 - recorded on the job, never raised out of a background task
        job.status, job.error = "failed", _error_text(exc)
    finally:
        if cleanup is not None:
            for child in cleanup.glob("*"):
                child.unlink(missing_ok=True)
            cleanup.rmdir()
    _write_job(store, job)


def _new_job(settings: Settings, profile: str) -> JobRecord:
    now = datetime.now(UTC)
    return JobRecord(
        id=uuid.uuid4().hex[:12],
        tenant_id=settings.tenant_id,
        status="queued",
        profile=profile,
        created_at=now,
        updated_at=now,
    )


@app.post("/jobs", status_code=202)
def create_job(
    req: AssessRequest,
    background: BackgroundTasks,
    principal: Principal = Depends(auth),
    settings: Settings = Depends(settings_dep),
):
    _check_request_source(req.source_uri, settings)
    s = _tenant_settings(settings, principal)
    job = _new_job(s, req.profile)
    _write_job(make_blob_store(s, "reports"), job)
    background.add_task(
        _execute_job,
        job,
        req.source_uri,
        req.include_evidence_snippets,
        s,
        None,
        req.share_safe,
        req.include_answers,
        req.engagement_terms,
    )
    return job.model_dump(mode="json")


@app.post("/jobs/upload", status_code=202)
def create_job_from_upload(
    background: BackgroundTasks,
    files: list[UploadFile] = File(...),
    profile: str = "default",
    share_safe: bool = False,
    include_answers: bool = False,
    engagement_terms: list[str] = Form(default_factory=list),
    principal: Principal = Depends(auth),
    settings: Settings = Depends(settings_dep),
):
    s = _tenant_settings(settings, principal)
    terms = _request_terms(engagement_terms)  # refuse an oversized list before the job is queued
    job = _new_job(s, profile)
    staging = Path(tempfile.mkdtemp(prefix=f"readiness-job-{job.id}-"))  # removed by the job when it finishes
    _save_uploads(files, staging, settings)
    _write_job(make_blob_store(s, "reports"), job)
    background.add_task(_execute_job, job, f"file://{staging}", False, s, staging, share_safe, include_answers, terms)
    return job.model_dump(mode="json")


@app.get("/jobs/{job_id}")
def get_job(job_id: str, principal: Principal = Depends(auth), settings: Settings = Depends(settings_dep)):
    store = make_blob_store(_tenant_settings(settings, principal), "reports")
    if not _JOB_ID_RE.match(job_id):
        raise HTTPException(404, "unknown job")
    key = _job_key(principal.tenant_id, job_id)
    if not store.exists(key):
        raise HTTPException(404, "unknown job")
    return json.loads(store.get(key))


# ---------------------------------------------------------------------------
# Reports (tenant-scoped)
# ---------------------------------------------------------------------------
@app.get("/assessments/{run_id}")
def get_report(run_id: str, principal: Principal = Depends(auth), settings: Settings = Depends(settings_dep)):
    store = make_blob_store(_tenant_settings(settings, principal), "reports")
    key = _tenant_key(principal.tenant_id, run_id, "report.json")
    if not store.exists(key):
        raise HTTPException(404, "unknown assessment")
    return json.loads(store.get(key))


@app.get("/assessments/{run_id}/report.md", response_class=PlainTextResponse)
def get_report_md(run_id: str, principal: Principal = Depends(auth), settings: Settings = Depends(settings_dep)):
    store = make_blob_store(_tenant_settings(settings, principal), "reports")
    key = _tenant_key(principal.tenant_id, run_id, "report.md")
    if not store.exists(key):
        raise HTTPException(404, "unknown assessment")
    return store.get(key).decode()


@app.get("/assessments/{run_id}/diff/{other}")
def get_diff(
    run_id: str,
    other: str,
    format: Literal["json", "md"] = "json",
    principal: Principal = Depends(auth),
    settings: Settings = Depends(settings_dep),
):
    """What changed from run `other` (the earlier one) to run `run_id` (API-08): the checks whose verdict moved,
    the documents that moved them, and whether the two runs are like for like. Both runs must belong to the
    caller's tenant. `format=md` returns the same comparison as Markdown."""
    store = make_blob_store(_tenant_settings(settings, principal), "reports")
    reports = []
    for rid in (other, run_id):
        key = _tenant_key(principal.tenant_id, rid, "report.json")
        if not store.exists(key):
            raise HTTPException(404, "unknown assessment")
        reports.append(AssessmentReport.model_validate_json(store.get(key)))
    diff = diff_reports(reports[0], reports[1])
    if format == "md":
        return PlainTextResponse(render_diff(diff), media_type="text/markdown")
    return diff.model_dump(mode="json")


@app.get(
    "/assessments/{run_id}/report.pdf",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}, "description": "The report rendered as PDF"},
        404: {"description": "Unknown assessment (or not this tenant's)"},
        501: {"description": "PDF export not installed on this deployment (`pdf` extra)"},
    },
)
def get_report_pdf(run_id: str, principal: Principal = Depends(auth), settings: Settings = Depends(settings_dep)):
    """Render the stored report.json to PDF on demand (nothing extra is stored); same tenant rules as the JSON."""
    store = make_blob_store(_tenant_settings(settings, principal), "reports")
    key = _tenant_key(principal.tenant_id, run_id, "report.json")
    if not store.exists(key):
        raise HTTPException(404, "unknown assessment")
    report = AssessmentReport.model_validate_json(store.get(key))
    try:
        data = render_pdf(report)
    except PdfExportUnavailableError as exc:
        raise HTTPException(501, str(exc)) from exc
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="report-{report.id}.pdf"'},
    )
