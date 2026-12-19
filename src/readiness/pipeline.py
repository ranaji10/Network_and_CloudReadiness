"""The assessment pipeline. One function, `run_assessment`, wires the ports together:

    source -> extract -> classify -> redact -> score (rules [+ LLM]) -> recommend -> report

It is the same code path for the CLI, the HTTP API and the ADK agent, so behaviour cannot drift
between surfaces."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import structlog

from readiness import __version__
from readiness.adapters.registry import make_answers_source, make_llm, make_source
from readiness.config import Settings
from readiness.guardrails.audit import AuditLog
from readiness.guardrails.policy import GuardedLLM
from readiness.guardrails.redaction import Redactor, share_safe_label, share_safe_ref
from readiness.guardrails.terms import EngagementTerms
from readiness.ingestion.classify import classify_all, llm_refine_classification
from readiness.ingestion.extract import extract_document
from readiness.models import AssessmentReport, DocClass, ExtractedDocument, RedactionSummary
from readiness.ports import DocumentSource, LLMProvider
from readiness.questionnaire import answers_dir, evidence_text, is_answers_document
from readiness.recommend.checklist import build_checklist, load_requested_documents, match_requested
from readiness.recommend.engine import recommend
from readiness.recommend.waves import load_wave_config, plan_waves
from readiness.report.markdown import render
from readiness.scoring.engine import composite, score_domain
from readiness.scoring.profiles import load_domains, load_gap_language, load_profile

log = structlog.get_logger()


def ingest(source: DocumentSource, settings: Settings, audit: AuditLog) -> list[ExtractedDocument]:
    docs: list[ExtractedDocument] = []
    ocr = settings.ocr_options()
    for ref in source.list():
        try:
            raw = source.read(ref)
        except Exception as exc:  # noqa: BLE001
            audit.event("doc.read_error", doc=ref.id, error=type(exc).__name__)
            docs.append(ExtractedDocument(ref=ref, text="", extraction_error=f"read: {type(exc).__name__}"))
            continue
        extracted = extract_document(ref.name, raw, settings.max_text_chars, ocr)
        text, truncated, err = extracted.text, extracted.truncated, extracted.error
        answers = 0
        if text and is_answers_document(text):
            # A stored questionnaire (AGT-03): score the answer bodies only, never the quoted questions.
            text, answers = evidence_text(text)
            classes, conf = ([DocClass.QUESTIONNAIRE], 1.0) if answers else ([DocClass.IRRELEVANT], 0.0)
        else:
            classes, conf = classify_all(ref.name, text) if text else ([DocClass.IRRELEVANT], 0.0)
        cls = classes[0]
        docs.append(
            ExtractedDocument(
                ref=ref,
                text=text,
                classification=cls,
                classes=classes,
                classification_confidence=conf,
                truncated=truncated,
                extraction_error=err,
                answers=answers,
                ocr_pages=extracted.ocr_pages,
            )
        )
        audit.event(
            "doc.ingested",
            doc=ref.id,
            chars=len(text),
            cls=str(cls),
            truncated=truncated,
            error=err or "",
            answers=answers,
            ocr_pages=extracted.ocr_pages,
        )
    return docs


def engagement_terms(settings: Settings) -> EngagementTerms:
    """The operator's names for this engagement (GRD-13): the terms file, then the inline list."""
    terms = EngagementTerms.from_file(settings.engagement_terms_file) if settings.engagement_terms_file else None
    return (terms or EngagementTerms()).extend(settings.engagement_terms)


def run_assessment(
    source_uri: str,
    settings: Settings,
    profile_id: str | None = None,
    llm: LLMProvider | None = None,
    write_outputs: bool = True,
    include_answers: bool | None = None,
) -> tuple[AssessmentReport, str]:
    """Returns (report, markdown). Writes report.json / report.md / audit.jsonl into the workspace.

    With `settings.share_safe` (GRD-09) the report is rendered for sharing outside the tenant: redaction is
    forced to `mask` (no reversible pseudonyms), evidence snippets are off and every document name is replaced
    by an opaque label before scoring, so nothing downstream (evidence, warnings, model prompts) sees a name.
    The label-to-name map goes to audit.jsonl only, which stays in the tenant workspace.

    Engagement terms (`settings.engagement_terms_file` / `engagement_terms`, GRD-13) are replaced in document
    text and in document names before scoring, so the report, the wave table and every prompt carry the
    pseudonym. A document's `uri` is left alone: it is the operator's storage pointer, needed to re-run, and is
    never sent to a model.

    `include_answers` (default `settings.include_answers`) also ingests the tenant's stored questionnaire
    answers (`<workspace>/<tenant>/answers/`, AGT-03) as a second source tagged `answers`."""
    run_id = uuid.uuid4().hex[:12]
    share_safe = settings.share_safe
    redaction_mode = "mask" if share_safe else settings.redaction_mode
    include_snippets = False if share_safe else settings.include_evidence_snippets
    include = settings.include_answers if include_answers is None else include_answers
    profile = load_profile(settings.config_dir, profile_id or settings.default_profile)
    domains = load_domains(settings.config_dir, profile)
    terms = engagement_terms(settings)  # before anything is read: a bad terms file stops the run
    out_dir = Path(settings.workspace_dir) / settings.tenant_id / run_id
    audit = AuditLog(out_dir / "audit.jsonl" if write_outputs else None, run_id, settings.tenant_id)
    audit.event(
        "run.start",
        profile=profile.id,
        source_scheme=source_uri.split("://")[0],
        llm=settings.llm_provider,
        redaction=redaction_mode,
        share_safe=share_safe,
        include_answers=include,
        judge_max_docs=settings.judge_max_docs_per_pillar,
        judge_batch_chars=settings.judge_batch_chars,
        engagement_terms=len(terms),  # a count; the names themselves never reach the audit log
    )

    redactor = Redactor.from_config(redaction_mode, Path(settings.config_dir) / "redaction.yaml", terms)
    source = make_source(source_uri, settings)
    docs = ingest(source, settings, audit)
    # Requested-document checklist (REC-08): matched on the names as delivered, before any name is hidden.
    requested = match_requested(docs, profile, load_requested_documents(Path(settings.config_dir)))
    if share_safe:
        # Swap names for opaque labels before anything else runs. The original name is recorded here, in the
        # audit log, and nowhere else in the run output.
        for d in docs:
            audit.event("doc.share_safe_label", doc=d.ref.id, label=share_safe_label(d.ref), name=d.ref.name[:200])
            d.ref = share_safe_ref(d.ref)
    warnings: list[str] = []
    # Where the documents came from is kept for re-runs, except in a share-safe report: a folder, bucket or Drive
    # id names the client as surely as a file name does.
    extra: dict[str, Any] = {} if share_safe else {"source_uri": source_uri}
    if include:
        folder = answers_dir(settings)
        answer_docs = ingest(make_answers_source(folder, settings), settings, audit) if folder.is_dir() else []
        docs += answer_docs
        extra["answer_documents"] = len(answer_docs)
        extra["answers_included"] = sum(d.answers for d in answer_docs)
        audit.event("answers.ingested", docs=len(answer_docs), answers=extra["answers_included"])
        if not answer_docs:
            warnings.append("Answers were requested but no questionnaire answers are stored for this tenant.")
    if not any(d.is_relevant for d in docs):
        warnings.append("No relevant documents were found; every check is 'no evidence'.")

    # Redact before anything can leave the process. Scoring runs on redacted text too, so a report
    # can never contain an identifier the redaction policy would have hidden from the model.
    for d in docs:
        d.text = redactor.redact(d.text)
        if terms and not share_safe:  # share-safe names are opaque labels already
            d.ref = d.ref.model_copy(update={"name": redactor.redact_name(d.ref.name)})

    guarded: GuardedLLM | None = None
    if settings.use_llm_judge or settings.use_llm_classifier:
        guarded = GuardedLLM(llm or make_llm(settings), settings, redactor, audit)
    if settings.use_llm_classifier and guarded is not None:
        docs = llm_refine_classification(docs, guarded)
        audit.event("docs.llm_classified", provider=guarded.name)
    judge = guarded if settings.use_llm_judge else None

    gaps = load_gap_language(Path(settings.config_dir))
    scores = [
        score_domain(
            dom,
            docs,
            profile,
            judge,
            include_snippets,
            judge_max_docs=settings.judge_max_docs_per_pillar,
            judge_batch_chars=settings.judge_batch_chars,
            gaps=gaps,
        )
        for dom in domains
    ]
    overall, coverage = composite(scores, profile)
    recs = recommend(scores, profile, settings.config_dir)
    waves = None
    if profile.migration_waves:
        # Runs on the redacted, classified documents; the plan carries pseudonymised labels and config signals only.
        waves = plan_waves(docs, load_wave_config(Path(settings.config_dir)), opaque_labels=share_safe)
        if not waves.inventory_documents:
            warnings.append("Migration waves: no document was classified as inventory, so no wave plan was produced.")
        audit.event("waves.planned", inventory_docs=len(waves.inventory_documents), systems=waves.total_systems)
    checklist = build_checklist(requested, {d.ref.id: d.ref.name for d in docs}) if requested else None
    if checklist is not None:
        audit.event(
            "requested_documents",
            expected=checklist.expected,
            found=checklist.found,
            likely=checklist.likely,
            missing=checklist.missing,
        )
    usage = guarded.usage_summary() if guarded is not None else None
    if usage:
        extra["llm_usage"] = usage
    report = AssessmentReport(
        id=run_id,
        tenant_id=settings.tenant_id,
        profile=profile.id,
        profile_version=profile.version,
        tool_version=__version__,
        documents=[d.ref for d in docs],
        document_classes={d.ref.id: str(d.classification) for d in docs},
        domains=scores,
        overall_score=overall,
        overall_coverage=coverage,
        recommendations=recs,
        redaction=RedactionSummary(
            mode=redaction_mode, counts=redactor.summary(), share_safe=share_safe, engagement_terms=len(terms)
        ),
        llm_provider=(guarded.name if guarded else "none"),
        migration_waves=waves,
        requested_documents=checklist,
        extra=extra,
        warnings=warnings + [f"{d.ref.name}: {d.extraction_error}" for d in docs if d.extraction_error],
    )
    md = render(report)
    if write_outputs:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "report.json").write_text(report.model_dump_json(indent=1))
        (out_dir / "report.md").write_text(md)
        if redaction_mode == "pseudonymize" and settings.provider == "local" and redactor.mapping:
            # Reverse mapping stays local-only, never uploaded. Lets an analyst de-pseudonymise on site.
            (out_dir / "pseudonym_mapping.local.json").write_text(json.dumps(redactor.mapping, indent=1))
    audit.event(
        "run.end",
        score=overall,
        coverage=coverage,
        docs=len(docs),
        recs=len(recs),
        llm_calls=usage["calls"] if usage else 0,
        input_tokens=usage["input_tokens"] if usage else 0,
        output_tokens=usage["output_tokens"] if usage else 0,
        estimated_cost_usd=usage["estimated_cost_usd"] if usage else None,
    )
    log.info(
        "assessment.done",
        run=run_id,
        score=overall,
        coverage=coverage,
        out=str(out_dir) if write_outputs else "",
    )
    return report, md
