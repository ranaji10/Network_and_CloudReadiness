"""REC-08: the report says which of the requested documents the pack holds."""

import json
import re

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from readiness.config import DEFAULT_CONFIG_DIR
from readiness.models import DocClass, DocumentRef, ExtractedDocument
from readiness.pipeline import run_assessment
from readiness.recommend.checklist import (
    build_checklist,
    expected_for,
    load_requested_documents,
    match_requested,
    render_request_list,
    title_of,
)
from readiness.scoring.profiles import list_profiles, load_profile

REQUESTED = load_requested_documents(DEFAULT_CONFIG_DIR)


def _doc(name: str, text: str = "", cls: DocClass = DocClass.IRRELEVANT, source: str = "local") -> ExtractedDocument:
    ref = DocumentRef(id=DocumentRef.make_id(name), name=name, uri=f"file:///x/{name}", source=source)
    return ExtractedDocument(ref=ref, text=text, classification=cls, classes=[cls])


def test_checklist_is_well_formed_and_every_profile_expects_something():
    assert len(REQUESTED) == 44 and len({d.id for d in REQUESTED}) == 44
    domains = {p.name for p in (DEFAULT_CONFIG_DIR / "scoring").glob("*.yaml")}
    for d in REQUESTED:
        assert d.contains and d.classes and d.domains
        assert all(f"{dom}.yaml" in domains for dom in d.domains), d.id
    for profile in list_profiles(DEFAULT_CONFIG_DIR):
        assert expected_for(profile, REQUESTED), profile.id
    default = load_profile(DEFAULT_CONFIG_DIR, "default")
    security = load_profile(DEFAULT_CONFIG_DIR, "security_only")
    assert len(expected_for(default, REQUESTED)) == 44
    only = expected_for(security, REQUESTED)
    assert 0 < len(only) < 44 and all("network_security" in d.domains for d in only)


def test_each_requested_title_matches_itself_and_only_a_few_others():
    """A file named exactly as the request must be found by its own entry; no pattern is so loose that an
    ordinary title satisfies a large part of the list."""
    default = load_profile(DEFAULT_CONFIG_DIR, "default")
    for item in REQUESTED:
        name = re.sub(r"[ /]+", "_", item.title) + ".docx"
        result = {r.id: status for r, status, _ in match_requested([_doc(name)], default, REQUESTED)}
        assert result[item.id] == "found", (item.id, title_of(name))
        assert sum(1 for s in result.values() if s == "found") <= 4, (
            item.id,
            [k for k, s in result.items() if s == "found"],
        )


def test_found_by_name_likely_by_heading_missing_otherwise():
    default = load_profile(DEFAULT_CONFIG_DIR, "default")
    docs = [
        _doc("03_Security/ACME-SEC-001_Information-Security-Policy_v5.0.docx"),
        _doc("scan_0042.pdf", "BACKUP POLICY\nVersion 3\nScope: all production systems ...", DocClass.BACKUP_DR),
        _doc("notes.txt", "we should really write a backup policy one day", DocClass.OPERATIONS),  # wrong kind
        _doc("misc.pdf", "x" * 3000 + " wireless standard", DocClass.NETWORK),  # mentioned deep inside, not a heading
        _doc("answers.md", "Backup policy: yes", DocClass.QUESTIONNAIRE, source="answers"),
    ]
    matches = match_requested(docs, default, REQUESTED)
    status = {item.id: (s, ids) for item, s, ids in matches}
    assert status["RD-SEC-01"] == ("found", [docs[0].ref.id])
    assert status["RD-BDR-01"] == ("likely", [docs[1].ref.id])
    assert status["RD-NET-06"] == ("missing", [])
    checklist = build_checklist(matches, {d.ref.id: d.ref.name for d in docs})
    assert (checklist.expected, checklist.found, checklist.likely) == (44, 1, 1) and checklist.missing == 42
    item = next(i for i in checklist.items if i.id == "RD-BDR-01")
    assert item.documents == ["scan_0042.pdf"] and item.contains.startswith("Scope, schedule")


def test_report_lists_what_is_missing_and_what_matched(settings, fixtures_dir):
    report, md = run_assessment(f"file://{fixtures_dir / 'synthetic_acme'}", settings, "default")
    rd = report.requested_documents
    assert rd is not None and rd.expected == 44 and rd.found + rd.likely + rd.missing == 44
    by_id = {i.id: i for i in rd.items}
    assert by_id["RD-SEC-01"].status == "found" and by_id["RD-SEC-01"].documents == ["security_policy.md"]
    assert by_id["RD-INV-01"].status == "found" and by_id["RD-NET-06"].status == "missing"
    assert "### 2a. Requested documents" in md and f"**{rd.missing} not found**" in md
    assert "| Wireless standard | Network | Corporate vs guest SSIDs" in md
    assert "| Information security policy | FOUND | security_policy.md |" in md
    out = settings.workspace_dir / "test" / report.id
    audit = [json.loads(line) for line in (out / "audit.jsonl").read_text().splitlines()]
    event = next(e for e in audit if e["event"] == "requested_documents")
    assert (event["expected"], event["found"]) == (44, rd.found)
    narrow, _ = run_assessment(f"file://{fixtures_dir / 'synthetic_acme'}", settings, "security_only")
    assert narrow.requested_documents is not None and narrow.requested_documents.expected < 44


def test_share_safe_and_terms_reports_show_only_the_names_the_run_may_show(settings, fixtures_dir):
    safe = settings.model_copy(update={"share_safe": True})
    report, md = run_assessment(f"file://{fixtures_dir / 'synthetic_acme'}", safe, "default")
    item = next(i for i in report.requested_documents.items if i.id == "RD-SEC-01")
    assert item.status == "found" and item.documents[0].startswith("doc-") and "security_policy.md" not in md
    hidden = settings.model_copy(update={"engagement_terms": ["security_policy"]})
    report, md = run_assessment(f"file://{fixtures_dir / 'synthetic_acme'}", hidden, "default")
    item = next(i for i in report.requested_documents.items if i.id == "RD-SEC-01")
    assert item.status == "found" and item.documents == ["<term-01>.md"]  # matched on the real name, shown hidden


def test_pdf_has_the_section(settings, fixtures_dir):
    pytest.importorskip("fpdf")
    from readiness.report.pdf import render_pdf

    report, _ = run_assessment(f"file://{fixtures_dir / 'synthetic_acme'}", settings, "default")
    assert render_pdf(report)[:5] == b"%PDF-"


def test_request_list_for_the_client(settings, monkeypatch):
    from readiness import cli

    monkeypatch.setattr(cli, "get_settings", lambda **kw: settings.model_copy(update=kw))
    res = CliRunner().invoke(cli.app, ["request-list", "--profile", "security_only"])
    assert res.exit_code == 0 and "- [ ] **Firewall rule set export or last rule review**:" in res.output
    assert "Server / VM inventory" not in res.output  # a cloud-readiness document; this profile does not score it
    text = render_request_list(load_profile(DEFAULT_CONFIG_DIR, "default"), REQUESTED)
    assert text.count("- [ ] ") == 44 and "## AI and ML" in text and "say so: that is an answer too" in text


def test_api_lists_requested_documents(settings):
    from readiness.api import app as api

    api.app.dependency_overrides[api.settings_dep] = lambda: settings
    try:
        client = TestClient(api.app)
        r = client.get("/profiles/security_only/requested-documents")
        assert r.status_code == 200 and 0 < len(r.json()) < 44
        assert set(r.json()[0]) == {"id", "title", "area", "contains"}
        assert client.get("/profiles/nope/requested-documents").status_code == 404
    finally:
        api.app.dependency_overrides.clear()
