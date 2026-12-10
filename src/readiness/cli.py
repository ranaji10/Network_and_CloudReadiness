"""Command-line surface. `readiness --help`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from readiness.config import get_settings
from readiness.guardrails.terms import EngagementTermsError

if TYPE_CHECKING:
    from readiness.models import AssessmentReport

app = typer.Typer(help="Network security, cloud readiness and agentic-AI readiness assessor.", no_args_is_help=True)


@app.command()
def assess(
    source: str = typer.Argument(
        ..., help="Folder path, or gs://bucket/prefix, s3://bucket/prefix, gdrive://<folder-id-or-url>"
    ),
    profile: str = typer.Option("default", help="Scoring profile id from config/profiles"),
    out: Path | None = typer.Option(None, help="Workspace directory (default READINESS_WORKSPACE_DIR)"),
    snippets: bool | None = typer.Option(
        None,
        "--snippets/--no-snippets",
        help="Include evidence snippets (default: READINESS_INCLUDE_EVIDENCE_SNIPPETS)",
    ),
    llm_judge: bool | None = typer.Option(
        None,
        "--llm-judge/--no-llm-judge",
        help="Refine rule verdicts with the model (default: READINESS_USE_LLM_JUDGE)",
    ),
    llm_classifier: bool | None = typer.Option(
        None,
        "--llm-classifier/--no-llm-classifier",
        help="Re-classify unsure documents with the model (default: READINESS_USE_LLM_CLASSIFIER)",
    ),
    share_safe: bool | None = typer.Option(
        None,
        "--share-safe/--no-share-safe",
        help="Render for sharing outside the tenant: mask redaction, no snippets, opaque document labels "
        "(default: READINESS_SHARE_SAFE)",
    ),
    include_answers: bool | None = typer.Option(
        None,
        "--include-answers/--no-include-answers",
        help="Also score the questionnaire answers stored with `readiness answer` (default: READINESS_INCLUDE_ANSWERS)",
    ),
    terms_file: Path | None = typer.Option(
        None,
        "--terms-file",
        help="Engagement term list: client, site and people names to replace in text, document names and prompts "
        "(YAML or one name per line; default: READINESS_ENGAGEMENT_TERMS_FILE)",
    ),
    term: list[str] | None = typer.Option(None, "--term", help="One more name to replace (repeatable)"),
    print_md: bool = typer.Option(True, "--print/--no-print", help="Print the markdown report"),
    pdf: bool = typer.Option(False, "--pdf", help="Also write report.pdf to the run folder (needs the `pdf` extra)"),
):
    """Assess a document source. Flags override the environment only when given explicitly."""
    from readiness.pipeline import run_assessment

    overrides: dict[str, object] = {}
    if snippets is not None:
        overrides["include_evidence_snippets"] = snippets
    if llm_judge is not None:
        overrides["use_llm_judge"] = llm_judge
    if llm_classifier is not None:
        overrides["use_llm_classifier"] = llm_classifier
    if share_safe is not None:
        overrides["share_safe"] = share_safe
    if include_answers is not None:
        overrides["include_answers"] = include_answers
    if out:
        overrides["workspace_dir"] = out
    if terms_file is not None:
        overrides["engagement_terms_file"] = terms_file
    settings = get_settings(**overrides)
    if term:
        settings = settings.model_copy(update={"engagement_terms": [*settings.engagement_terms, *term]})
    try:
        report, md = run_assessment(source, settings, profile)
    except EngagementTermsError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if print_md:
        typer.echo(md)
    run_dir = Path(settings.workspace_dir) / settings.tenant_id / report.id
    if pdf:
        _write_pdf(report, run_dir / "report.pdf")
    answers = f" answers={report.extra['answers_included']}" if "answers_included" in report.extra else ""
    typer.echo(
        f"[done] run={report.id} score={report.overall_score} coverage={report.overall_coverage} "
        f"llm={report.llm_provider}{answers} -> {run_dir}",
        err=True,
    )


def _write_pdf(report: AssessmentReport, out: Path) -> None:
    from readiness.report.pdf import PdfExportUnavailableError, render_pdf

    try:
        data = render_pdf(report)
    except PdfExportUnavailableError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from exc
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    typer.echo(f"[pdf] {out} ({len(data)} bytes)", err=True)


@app.command("export-pdf")
def export_pdf(
    report_json: Path = typer.Argument(..., help="report.json of an existing run (workspace/<tenant>/<run>/)"),
    out: Path | None = typer.Option(None, help="Output file (default: report.pdf next to the input)"),
):
    """Render an existing run's report.json to PDF (needs the `pdf` extra)."""
    from readiness.models import AssessmentReport

    report = AssessmentReport.model_validate_json(report_json.read_text())
    _write_pdf(report, out or report_json.with_name("report.pdf"))


@app.command()
def diff(
    baseline: Path = typer.Argument(..., help="report.json of the earlier run"),
    current: Path = typer.Argument(..., help="report.json of the later run"),
    as_json: bool = typer.Option(False, "--json", help="Print the comparison as JSON instead of Markdown"),
):
    """What moved the score between two runs: changed verdicts and the documents behind them (API-08)."""
    from readiness.models import AssessmentReport
    from readiness.report.diff import diff_reports, render_diff

    result = diff_reports(
        AssessmentReport.model_validate_json(baseline.read_text()),
        AssessmentReport.model_validate_json(current.read_text()),
    )
    typer.echo(result.model_dump_json(indent=1) if as_json else render_diff(result))


@app.command()
def answer(
    run_id: str = typer.Argument(..., help="Run id of the report whose discovery questions are being answered"),
    from_file: Path | None = typer.Option(
        None,
        "--from",
        help="YAML/JSON file: a list of {check_id, answer, question?} or a mapping with an 'answers' key",
    ),
    check: list[str] | None = typer.Option(None, "--check", help="Check id, e.g. NS-PER-02 (repeatable)"),
    answer_text: list[str] | None = typer.Option(
        None, "--answer", help="Answer for the --check given in the same position (repeatable)"
    ),
    out: Path | None = typer.Option(None, help="Workspace directory (default READINESS_WORKSPACE_DIR)"),
):
    """Store answers to a report's discovery questions as a document in the tenant workspace (AGT-03).

    Re-run with `readiness assess <source> --include-answers` to score them; the answers are redacted and
    scored like any other document and purged with `readiness tenant purge`."""
    import yaml

    from readiness.questionnaire import parse_answer_file, store_answers

    entries: list[object] = []
    if from_file:
        loaded = yaml.safe_load(from_file.read_text())
        entries += loaded if isinstance(loaded, list) else list((loaded or {}).get("answers", []))
    checks, texts = check or [], answer_text or []
    if len(checks) != len(texts):
        raise typer.BadParameter("--check and --answer must be given the same number of times, in matching order")
    entries += [{"check_id": c, "answer": a} for c, a in zip(checks, texts, strict=True)]
    if not entries:
        raise typer.BadParameter("give --from <file> and/or --check/--answer pairs")
    settings = get_settings(**({"workspace_dir": out} if out else {}))
    try:
        stored = store_answers(parse_answer_file(entries, run_id), settings)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(f"stored {stored.answers} answer(s) for {len(stored.checks)} check(s) -> {stored.path}")
    typer.echo(f"document id {stored.document_id}; score them with: readiness assess <source> --include-answers")


@app.command()
def profiles():
    """List scoring profiles."""
    from readiness.scoring.profiles import list_profiles

    for p in list_profiles(get_settings().config_dir):
        typer.echo(f"{p.id:16} {p.name}  domains={[d.id for d in p.domains]}")


@app.command("request-list")
def request_list(
    profile: str = typer.Option("default", help="Scoring profile id from config/profiles"),
    out: Path | None = typer.Option(None, help="Write the Markdown list to this file instead of printing it"),
):
    """The documents to ask a client for before an assessment under this profile (REC-08), as Markdown."""
    from readiness.recommend.checklist import load_requested_documents, render_request_list
    from readiness.scoring.profiles import load_profile

    settings = get_settings()
    text = render_request_list(
        load_profile(settings.config_dir, profile), load_requested_documents(settings.config_dir)
    )
    if out:
        out.write_text(text)
        typer.echo(f"wrote {out}", err=True)
    else:
        typer.echo(text)


@app.command()
def checks(domain: str = typer.Argument("network_security")):
    """List checks in a scoring domain."""
    from readiness.scoring.profiles import load_domain

    d = load_domain(get_settings().config_dir, domain)
    for p in d.pillars:
        typer.echo(f"\n{p.id} ({p.name}, weight {p.weight})")
        for c in p.checks:
            typer.echo(f"  {c.id:12} {c.points:>3g} pts  {c.title}  [{', '.join(c.ccm)}]")


@app.command()
def controls(term: str):
    """Search the CSA CCM v4.1 control catalog."""
    from readiness.scoring.catalog import search

    for c in search(term):
        typer.echo(f"{c['id']:10} {c['title']}  ({len(c['questions'])} CAIQ questions)")


def _cli_terms(terms_file: Path | None, term: list[str] | None):
    """Engagement terms for the review commands: the file (flag, else the setting), the setting's inline list,
    then any --term."""
    from readiness.pipeline import engagement_terms

    settings = get_settings(**({"engagement_terms_file": terms_file} if terms_file is not None else {}))
    try:
        return settings, engagement_terms(settings).extend(term or [])
    except EngagementTermsError as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command()
def redact(
    path: Path,
    mode: str = "pseudonymize",
    terms_file: Path | None = typer.Option(None, "--terms-file", help="Engagement term list (YAML or text)"),
    term: list[str] | None = typer.Option(None, "--term", help="One more name to replace (repeatable)"),
):
    """Show what the redactor would do to a text file (useful to tune config/redaction.yaml and a terms file)."""
    from readiness.guardrails.redaction import Redactor

    settings, terms = _cli_terms(terms_file, term)
    r = Redactor.from_config(mode, settings.config_dir / "redaction.yaml", terms)
    typer.echo(r.redact(path.read_text(errors="replace")))
    typer.echo(json.dumps(r.summary()), err=True)


@app.command("suggest-terms")
def suggest_terms_cmd(
    source: str = typer.Argument(..., help="Folder path or source URI of the document pack under review"),
    terms_file: Path | None = typer.Option(None, "--terms-file", help="Terms already listed; their matches are hidden"),
    term: list[str] | None = typer.Option(None, "--term", help="One more name already listed (repeatable)"),
    min_count: int = typer.Option(3, help="Show a candidate only when it occurs at least this often"),
    top: int = typer.Option(40, help="Candidates per group"),
):
    """List what still looks like a name after redaction, as a draft terms file (the GRD-04 review aid).

    Reads the pack exactly as an assessment would, redacts it with config/redaction.yaml and the terms given, and
    prints the most frequent capitalised phrases, host-like tokens and code families that remain, as commented
    YAML. Nothing is written or sent anywhere; the output goes to this terminal only. Uncomment what is a name
    of the client, its people, sites or systems, run again, and repeat until nothing of theirs is left. Leave
    technology product names alone: they are evidence."""
    import yaml

    from readiness.adapters.registry import make_source
    from readiness.guardrails.audit import AuditLog
    from readiness.guardrails.redaction import Redactor, default_rules_path
    from readiness.guardrails.terms import suggest_terms
    from readiness.pipeline import ingest

    settings, terms = _cli_terms(terms_file, term)
    rules = settings.config_dir / "redaction.yaml"
    redactor = Redactor.from_config("pseudonymize", rules, terms)
    docs = ingest(make_source(source, settings), settings, AuditLog(None, "suggest-terms", settings.tenant_id))
    texts = [redactor.redact(d.text) for d in docs] + [redactor.redact_name(d.ref.name) for d in docs]
    stopwords = (yaml.safe_load((rules if rules.exists() else default_rules_path()).read_text()) or {}).get(
        "suggest_stopwords", []
    )
    found = suggest_terms(texts, stopwords, min_count, top)
    typer.echo(f"# {len(docs)} document(s) read; {len(terms)} term(s) and pattern(s) already in force.")
    typer.echo("# Candidates that survive redaction (occurrences). Uncomment the ones that are names.")
    for group, category in (("phrases", "organisation"), ("hosts", "hosts"), ("codes", "sites")):
        typer.echo(f"{category}:  # from {group}; move each name to the category it belongs to")
        for value, n in found[group]:
            typer.echo(f"  # - {json.dumps(value, ensure_ascii=False)}  # {n}")
    typer.echo(json.dumps({"redaction_counts": redactor.summary()}), err=True)


@app.command()
def serve(host: str = "0.0.0.0", port: int = 8080):  # noqa: S104 - container entrypoint
    """Run the HTTP API."""
    import uvicorn

    uvicorn.run("readiness.api.app:app", host=host, port=port)


@app.command()
def mcp():
    """Run the MCP server on stdio (Claude Code, Claude Desktop and other MCP clients). Needs `readiness[mcp]`."""
    from readiness.agents.mcp_server import build_server, route_logs_to_stderr

    try:
        server = build_server()
    except ImportError as exc:
        typer.echo(f"error: the MCP SDK is not installed ({exc}); install it with: uv sync --extra mcp", err=True)
        raise typer.Exit(code=1) from None
    route_logs_to_stderr()  # stdout belongs to the protocol
    server.run(transport="stdio")


# --------------------------------------------------------------------------------------------------
# Tenant offboarding (MIG-05): export everything stored for a client, then purge it.
# --------------------------------------------------------------------------------------------------
tenant_app = typer.Typer(help="Per-tenant data export and deletion. See docs/runbooks/TENANT_OFFBOARDING.md.")
app.add_typer(tenant_app, name="tenant")


def _tenant_stores(store_kind: str):
    """The configured blob store for `store_kind` plus the local pipeline workspace, labelled."""
    from readiness.adapters.registry import make_blob_store
    from readiness.adapters.storage.local import LocalBlobStore
    from readiness.ports import BlobStore

    settings = get_settings()
    stores: dict[str, BlobStore] = {"workspace": LocalBlobStore(Path(settings.workspace_dir))}
    stores[store_kind] = make_blob_store(settings, store_kind)
    return stores


@tenant_app.command("export")
def tenant_export(
    tenant: str = typer.Argument(..., help="Tenant id (the READINESS_TENANT_ID the assessments ran with)"),
    out: Path | None = typer.Option(None, help="Zip to write (default ./<tenant>-export-<date>.zip)"),
    store: str = typer.Option(
        "reports", help="Which configured store to include besides the workspace: reports | uploads"
    ),
):
    """Write every stored artefact of a tenant to a zip with a manifest (keys, sizes, sha256)."""
    from datetime import UTC, datetime

    from readiness.tenancy import export_tenant

    out = out or Path(f"{tenant}-export-{datetime.now(UTC):%Y%m%d}.zip")
    manifest = export_tenant(_tenant_stores(store), tenant, out)
    typer.echo(f"exported {manifest['file_count']} files ({manifest['total_bytes']} bytes) -> {out}")
    typer.echo(f"manifest: {out.with_suffix('.manifest.json')}")


@tenant_app.command("purge")
def tenant_purge(
    tenant: str = typer.Argument(..., help="Tenant id"),
    store: str = typer.Option(
        "reports", help="Which configured store to purge besides the workspace: reports | uploads"
    ),
    yes: bool = typer.Option(False, "--yes", help="Actually delete. Without it only lists what would go."),
):
    """Delete every stored artefact of a tenant (workspace folder + the chosen store). Dry run unless --yes."""
    from readiness.tenancy import purge_tenant

    result = purge_tenant(_tenant_stores(store), tenant, dry_run=not yes)
    total = sum(len(v) for v in result.values())
    for label, keys in result.items():
        typer.echo(f"[{label}] {len(keys)} object(s)")
        for k in keys:
            typer.echo(f"  {k}")
    if yes:
        typer.echo(f"deleted {total} object(s) for tenant {tenant}")
    else:
        typer.echo(f"dry run: {total} object(s) would be deleted; re-run with --yes")


if __name__ == "__main__":
    app()
