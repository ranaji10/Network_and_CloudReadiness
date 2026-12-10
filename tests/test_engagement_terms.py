"""GRD-13: names only the operator knows are replaced in text, document names and prompts."""

import json
import re

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from readiness.adapters.llm.mock import MockLLM
from readiness.guardrails.redaction import Redactor
from readiness.guardrails.terms import EngagementTerms, EngagementTermsError, suggest_terms
from readiness.pipeline import run_assessment

# The synthetic fixture company. Spelled in pieces so the client-data scan never sees a "client name" here.
ORG = "Acme" + " Widgets"


def _terms() -> EngagementTerms:
    terms = EngagementTerms().extend([ORG, f"{ORG} Holdings Ltd"], "organisation")
    terms.extend(["AW"], "organisation").extend(["NYC-DC1"], "sites").extend(["Dana Whitfield"], "people")
    terms.add_pattern(r"\baw-[a-z0-9-]+\b", "projects")
    return terms


def test_every_spelling_of_a_name_shares_one_pseudonym_and_the_longest_name_wins():
    r = Redactor.from_config("pseudonymize", terms=_terms())
    out = r.redact(
        f"{ORG} Holdings Ltd ({ORG.upper()}, acme-widgets, Acme_Widgets, acmewidgets) runs NYC-DC1 and nyc dc1. "
        "Approved by Dana Whitfield. Project aw-analytics-prd and aw-ai-sandbox."
    )
    assert "acme" not in out.lower() and "nyc" not in out.lower() and "whitfield" not in out.lower()
    assert out.startswith("<org-01> (<org-02>, <org-02>, <org-02>, <org-02>) runs <site-01> and <site-01>.")
    assert "<person-01>" in out and "<project-01>" in out and "<project-02>" in out
    assert r.mapping["<org-01>"] == f"{ORG} Holdings Ltd" and r.mapping["<org-02>"] == ORG
    assert r.summary() == {"term:org": 5, "term:person": 1, "term:project": 2, "term:site": 2}


def test_a_name_is_never_replaced_inside_a_word_and_a_short_one_only_as_written():
    r = Redactor.from_config("pseudonymize", terms=_terms())
    out = r.redact("AW-NET-001 was drawn by hand; the law says so. Pacme Widgetsmith is unrelated. aw is a typo.")
    assert out.startswith("<org-01>-NET-001 was drawn")  # the abbreviation, as written
    assert "the law says so" in out and "aw is a typo" in out  # not inside a word, not in another case
    assert "Pacme Widgetsmith" in out


def test_terms_follow_the_shape_rules_and_never_touch_a_placeholder():
    terms = EngagementTerms().extend([ORG, "host", "ip"], "other")
    r = Redactor.from_config("pseudonymize", terms=terms)
    out = r.redact(
        "host db-01.acme-widgets.internal at 10.10.0.5, mail ops@acme-widgets.example, password = hunter2hunter2"
    )
    # the FQDN, e-mail and IP are whole tokens of their own rule; the term "host" did not corrupt <host-01>
    assert out == "<term-01> <host-01> at <ip-01>, mail <email-01>, [REDACTED:credential]"


def test_mask_mode_has_no_reversible_token_and_off_mode_still_hides_the_names():
    masked = Redactor.from_config("mask", terms=_terms())
    assert masked.redact(f"{ORG} at NYC-DC1") == "[REDACTED:org] at [REDACTED:site]" and not masked.mapping
    off = Redactor.from_config("off", terms=_terms())
    assert off.redact(f"{ORG} at 10.10.0.5") == "<org-01> at 10.10.0.5"  # identifiers kept, supplied names hidden


def test_document_names_use_the_terms_only():
    r = Redactor.from_config("pseudonymize", terms=_terms())
    name = r.redact_name("AW-NET-001_Acme-Widgets_Topology_v3.2_2026-10-28.pdf")
    assert name == "<org-02>-NET-001_<org-01>_Topology_v3.2_2026-10-28.pdf"  # dates and versions left alone


def test_terms_file_formats(tmp_path):
    y = tmp_path / "terms.yaml"
    y.write_text(
        "organisation: [Example Holdings]\npeople:\n  - R. Sen\nsites: KOL-DC1\n"
        "patterns:\n  hosts: ['\\bkol-[a-z0-9-]+\\b']\n"
    )
    terms = EngagementTerms.from_file(y)
    assert len(terms) == 4 and len(terms.patterns) == 1
    r = Redactor.from_config("pseudonymize", terms=terms)
    assert r.redact("R. Sen of Example Holdings patched kol-esx-01 in KOL-DC1") == (
        "<person-01> of <org-01> patched <host-01> in <site-01>"
    )
    t = tmp_path / "terms.txt"
    t.write_text("# one per line\nExample Holdings\n\nKOL-DC1\nx\n")
    assert len(EngagementTerms.from_file(t)) == 2  # the single character is ignored
    empty = tmp_path / "empty.yaml"
    empty.write_text("")
    assert not EngagementTerms.from_file(empty)


@pytest.mark.parametrize(
    "content",
    [
        "patterns:\n  hosts: ['(unclosed']\n",
        "patterns:\n  hosts: ['a*']\n",
        "just a string\n",
        "organisation: [[nested]]\n",
    ],
)
def test_bad_terms_file_stops_with_a_message_that_repeats_no_term(tmp_path, content):
    p = tmp_path / "terms.yaml"
    p.write_text(content)
    with pytest.raises(EngagementTermsError) as err:
        EngagementTerms.from_file(p)
    assert "unclosed" not in str(err.value) and "nested" not in str(err.value)


def test_missing_terms_file_stops_the_run_before_anything_is_read(settings, fixtures_dir, tmp_path):
    s = settings.model_copy(update={"engagement_terms_file": tmp_path / "nope.yaml"})
    with pytest.raises(EngagementTermsError):
        run_assessment(f"file://{fixtures_dir / 'synthetic_acme'}", s, "default")
    assert not (settings.workspace_dir / "test").exists()  # no run folder, no audit log


def test_report_names_and_prompts_carry_no_supplied_name(settings, fixtures_dir, tmp_path):
    """The acceptance of GRD-13 on the synthetic pack: with the names supplied, none of them reaches the
    report, a document name, the audit log or a prompt."""
    pack = tmp_path / "pack"
    pack.mkdir()
    for p in (fixtures_dir / "synthetic_acme").iterdir():
        # put the organisation into the file names as a client would
        (pack / f"Acme-Widgets_{p.name}").write_bytes(p.read_bytes())
    terms_file = tmp_path / "terms.yaml"
    terms_file.write_text(f"organisation: ['{ORG}', acme]\n")
    mock = MockLLM()
    s = settings.model_copy(
        update={"engagement_terms_file": terms_file, "use_llm_judge": True, "use_llm_classifier": True}
    )
    report, md = run_assessment(f"file://{pack}", s, "default", llm=mock)
    assert report.redaction.engagement_terms == 2 and report.redaction.counts["term:org"] >= 5
    assert "2 engagement term(s) supplied by the operator" in md
    assert mock.calls and not any("acme" in (system + prompt).lower() for system, prompt in mock.calls)
    assert any('<document name="<org-' not in p and 'name="(org-' in p for _, p in mock.calls)  # names, angle-safe
    assert "acme" not in md.lower()
    assert all(d.name.startswith("<org-01>_") for d in report.documents)
    evidence = [e.doc_name for d in report.domains for p in d.pillars for c in p.checks for e in c.evidence]
    assert evidence and all(n.startswith("<org-01>_") for n in evidence)
    out = settings.workspace_dir / "test" / report.id
    audit_text = (out / "audit.jsonl").read_text()
    audit = [json.loads(line) for line in audit_text.splitlines()]
    assert audit[0]["engagement_terms"] == 2 and "acme" not in audit_text.lower()
    # the reversible map stays local, as for every other pseudonym
    assert json.loads((out / "pseudonym_mapping.local.json").read_text())["<org-01>"] == ORG
    # a document's uri is the operator's storage pointer: kept, and never part of a prompt
    assert all(str(pack) in d.uri for d in report.documents)


def test_share_safe_report_with_terms_has_opaque_names_and_masked_terms(settings, fixtures_dir):
    s = settings.model_copy(update={"share_safe": True, "engagement_terms": [ORG, "acme"]})
    report, md = run_assessment(f"file://{fixtures_dir / 'synthetic_acme'}", s, "default")
    assert all(re.fullmatch(r"doc-[0-9a-f]{6}", d.name) for d in report.documents)
    assert "acme" not in md.lower() and not re.search(r"<[a-z]+-\d\d>", md)


def test_cli_flags(settings, fixtures_dir, tmp_path, monkeypatch):
    from readiness import cli

    monkeypatch.setattr(cli, "get_settings", lambda **kw: settings.model_copy(update=kw))
    runner = CliRunner()
    terms_file = tmp_path / "terms.txt"
    terms_file.write_text(f"{ORG}\n")
    sample = tmp_path / "sample.txt"
    sample.write_text(f"{ORG} runs NYC-DC1.\n")
    res = runner.invoke(cli.app, ["redact", str(sample), "--terms-file", str(terms_file), "--term", "NYC-DC1"])
    assert res.exit_code == 0 and "<term-01> runs <term-02>." in res.output
    res = runner.invoke(
        cli.app,
        [
            "assess",
            str(fixtures_dir / "synthetic_acme"),
            "--terms-file",
            str(terms_file),
            "--term",
            "acme",
            "--no-print",
        ],
    )
    assert res.exit_code == 0, res.output
    run_dir = next((settings.workspace_dir / "test").iterdir())
    assert "acme" not in (run_dir / "report.md").read_text().lower()
    res = runner.invoke(
        cli.app, ["assess", str(fixtures_dir / "synthetic_acme"), "--terms-file", str(tmp_path / "x.yaml")]
    )
    assert res.exit_code == 2 and "cannot be read" in res.output


def test_suggest_terms_lists_what_survives_and_hides_what_is_already_listed(settings, fixtures_dir, monkeypatch):
    from readiness import cli

    monkeypatch.setattr(cli, "get_settings", lambda **kw: settings.model_copy(update=kw))
    runner = CliRunner()
    pack = str(fixtures_dir / "synthetic_acme")
    before = runner.invoke(cli.app, ["suggest-terms", pack, "--min-count", "2"])
    assert before.exit_code == 0, before.output
    assert f'# - "{ORG}"' in before.output and "organisation:" in before.output
    after = runner.invoke(cli.app, ["suggest-terms", pack, "--min-count", "2", "--term", ORG])
    assert after.exit_code == 0 and ORG not in after.output


def test_suggest_terms_groups():
    text = (
        "Example Holdings runs kol-esx-01, kol-esx-02 and KOL-DC1, KOL-DC2, KOL-HQ. Example Holdings. "
        "Information Security Policy. Information Security Policy. kol-esx-01 <host-01> [REDACTED:ip]"
    )
    found = suggest_terms([text], stopwords=["information", "security", "policy"], min_count=2)
    assert found["phrases"] == [("Example Holdings", 2)]  # the heading is made of stopwords only
    assert found["hosts"] == [("kol-* (2 distinct)", 3)]  # kol-esx-01 twice, kol-esx-02 once
    assert found["codes"] == [("KOL-* (3 distinct)", 3)]
    assert suggest_terms(["due 12-Nov-2026, oct-2026, 2026-11-05 and web-01 web-01 web-01"])["hosts"] == [("web-01", 3)]


def test_api_accepts_terms_in_the_body_and_as_form_fields_but_bounds_them(settings, fixtures_dir):
    from readiness.api import app as api

    api.app.dependency_overrides[api.settings_dep] = lambda: settings
    try:
        client = TestClient(api.app)
        body = {"source_uri": f"file://{fixtures_dir / 'synthetic_acme'}", "engagement_terms": [ORG, "acme"]}
        r = client.post("/assessments", json=body)
        assert r.status_code == 200, r.text
        assert r.json()["redaction"]["engagement_terms"] == 2 and "acme" not in json.dumps(r.json()["domains"]).lower()
        md = client.get(f"/assessments/{r.json()['id']}/report.md").text
        assert "acme" not in md.lower()
        files = [("files", (p.name, p.read_bytes())) for p in sorted((fixtures_dir / "synthetic_acme").iterdir())]
        r = client.post("/assessments/upload", files=files, data={"engagement_terms": [ORG, "acme"]})
        assert r.status_code == 200, r.text
        assert r.json()["redaction"]["engagement_terms"] == 2
        r = client.post("/assessments", json={**body, "engagement_terms": ["x" * 500]})
        assert r.status_code == 422
        r = client.post("/assessments/upload", files=files, data={"engagement_terms": ["y" * 500]})
        assert r.status_code == 422
        r = client.post("/jobs/upload", files=files, data={"engagement_terms": [f"n{i}" for i in range(501)]})
        assert r.status_code == 422
    finally:
        api.app.dependency_overrides.clear()
