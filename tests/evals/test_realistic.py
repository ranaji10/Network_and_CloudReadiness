"""SCR-10: the realistic pack. A fictional 45-document company submission and an answer key written by human
style review, independent of the engine (see realistic/README.md).

The answer key is in the repository; the documents are not (7 MB of Office files and PDFs). Put them in
`tests/evals/realistic/aamar_mach/docs/` (git-ignored) or point `READINESS_REALISTIC_PACK_DIR` at them and
these tests run; without them they skip, and only the key's own consistency is checked."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from readiness.config import DEFAULT_CONFIG_DIR, Settings
from readiness.models import AssessmentReport
from readiness.pipeline import run_assessment
from readiness.scoring.answer_key import compare, load_answer_key
from readiness.scoring.profiles import load_domains, load_profile

HERE = Path(__file__).parent / "realistic" / "aamar_mach"
KEY = load_answer_key(HERE / "answer_key.yaml")
PACK = Path(os.environ.get("READINESS_REALISTIC_PACK_DIR") or HERE / "docs")
HAS_PACK = PACK.is_dir() and any(p.is_file() for p in PACK.rglob("*"))
needs_pack = pytest.mark.skipif(not HAS_PACK, reason="realistic pack documents not present (see realistic/README.md)")

# Floors for the rule engine alone, set a little under what it reaches today (46/59 exact, 7 over-claims) so
# that a change which makes it worse fails, and one which makes it better is free to raise them.
MIN_EXACT = 0.72
MAX_OVER_CLAIMS = 9
MIN_WEAKNESSES_SURFACED = 0.80
SERVERS_IN_CMDB = 237  # 202 servers + 35 ESXi hosts in AM-INV-001


def test_answer_key_covers_exactly_the_shipped_checks():
    profile = load_profile(DEFAULT_CONFIG_DIR, KEY.profile)
    shipped = {c.id for d in load_domains(DEFAULT_CONFIG_DIR, profile) for p in d.pillars for c in p.checks}
    assert set(KEY.checks) == shipped
    assert all(k.documents for k in KEY.checks.values() if k.status != "unknown")


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict[str, AssessmentReport]:
    out: dict[str, AssessmentReport] = {}
    for name, profile, share_safe in (("default", "default", False), ("share_safe", "gcp_migration", True)):
        settings = Settings(
            _env_file=None,
            workspace_dir=tmp_path_factory.mktemp(name),
            config_dir=DEFAULT_CONFIG_DIR,
            share_safe=share_safe,
        )
        out[name], _ = run_assessment(str(PACK), settings, profile, write_outputs=False)
    return out


@needs_pack
def test_rule_engine_agreement_with_the_answer_key(runs):
    agreement = compare(runs["default"], KEY)
    detail = [f"{d.direction} {d.check_id} key={d.key.value} report={d.report.value}" for d in agreement.disagreements]
    assert agreement.exact_ratio >= MIN_EXACT, detail
    assert agreement.over_claims <= MAX_OVER_CLAIMS, detail
    assert agreement.weakness_ratio >= MIN_WEAKNESSES_SURFACED, detail
    # the first engine passed 57 of 59 checks on this pack; the key passes 18
    assert sum(n for cell, n in agreement.confusion.items() if cell.endswith("->met")) <= 30


@needs_pack
def test_documents_are_classified_by_what_they_are(runs):
    report = runs["default"]
    classes = {d.name.rsplit("/", 1)[-1][:10]: report.document_classes[d.id] for d in report.documents}
    want = {
        "AM-NET-003": "network",  # the firewall rule set was "identity" before ING-10
        "AM-BDR-002": "backup_dr",
        "AM-INV-001": "inventory",
        "AM-CMP-001": "compliance_audit",
        "AM-IAM-002": "identity",
        "AM-OPS-001": "operations",
        "AM-SEC-001": "security_policy",
        "AM-CON-001": "contract_license",
        "AM-AI-007_": "ai_ml",
    }
    assert {k: classes.get(k) for k in want} == want


@needs_pack
def test_wave_plan_counts_systems_not_lines_and_share_safe_carries_no_text(runs):
    report = runs["share_safe"]
    plan = report.migration_waves
    assert plan is not None
    assert abs(plan.total_systems - SERVERS_IN_CMDB) <= 0.1 * SERVERS_IN_CMDB, plan.total_systems
    assert all(re.fullmatch(r"system-\d{3}", s.system) for w in plan.waves for s in w.systems)
    dumped = report.model_dump_json()
    for leaked in ("Aamar", "aamarmach", "MachKart", "ColdTrack", "kdc1p-", "Chatterjee", "AM-NET-0", "Oracle EBS"):
        assert leaked not in dumped, leaked


@needs_pack
def test_engagement_terms_keep_every_listed_name_out_of_prompts_and_reports(tmp_path):
    """GRD-13 on the realistic pack: with the pack's term list in force, no listed name reaches a judge or
    classifier prompt, a document name or the report, and the verdicts do not move (names are not evidence)."""
    from readiness.adapters.llm.mock import MockLLM
    from readiness.guardrails.terms import EngagementTerms

    terms_file = HERE / "engagement_terms.yaml"
    terms = EngagementTerms.from_file(terms_file)
    mock = MockLLM()
    settings = Settings(
        _env_file=None,
        workspace_dir=tmp_path,
        config_dir=DEFAULT_CONFIG_DIR,
        engagement_terms_file=terms_file,
        use_llm_judge=True,
        use_llm_classifier=True,
    )
    report, md = run_assessment(str(PACK), settings, "default", llm=mock, write_outputs=False)
    assert len(mock.calls) >= 10 and report.redaction.engagement_terms == len(terms)
    sent = "\n".join(system + "\n" + prompt for system, prompt in mock.calls)
    rendered = md + report.model_dump_json(exclude={"documents": {"__all__": {"uri"}}, "extra": {"source_uri"}})
    tolerant, exact = terms._regexes()  # the redactor's own matchers: every surface must have gone through them
    assert tolerant is not None and exact is not None
    for where, text in (("prompt", sent), ("report", rendered)):
        for matcher in (tolerant, exact, *(p for p, _ in terms.patterns)):
            found = matcher.search(text)
            assert found is None, (where, found.group(0))
        # and an independent spot check that does not rely on those matchers
        lowered = text.lower()
        for leaked in ("aamar", "machkart", "coldtrack", "banerjee", "chatterjee", "kdc1p-", "kol-dc1", "am-analytics"):
            assert leaked not in lowered, (where, leaked)
    assert sum(n for k, n in report.redaction.counts.items() if k.startswith("term:")) > 10_000
    # the mock judge answers "unknown", so these are the rule verdicts: unchanged by hiding the names
    agreement = compare(report, KEY)
    assert agreement.exact_ratio >= MIN_EXACT and agreement.over_claims <= MAX_OVER_CLAIMS


@needs_pack
def test_every_requested_document_is_found_in_the_pack_it_was_written_against(runs):
    """REC-08: the pack was written to the 44-document request list, one document per item (the utilisation
    report is two files). Each item must be found by file name, and matched to its own document only."""
    rd = runs["default"].requested_documents
    assert rd is not None and (rd.expected, rd.found, rd.likely, rd.missing) == (44, 44, 0, 0)
    for item in rd.items:
        ids = {name.rsplit("/", 1)[-1].split("_", 1)[0] for name in item.documents}
        assert len(ids) == 1, (item.id, item.documents)
    matched = [name for item in rd.items for name in item.documents]
    assert len(matched) == len(set(matched)) == 45  # no document satisfies two requests
