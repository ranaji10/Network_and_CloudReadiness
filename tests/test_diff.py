"""API-08: run-to-run comparison. What moved the score, and which documents moved it."""

import shutil

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from readiness.models import CheckStatus
from readiness.pipeline import run_assessment
from readiness.report.diff import diff_reports, render_diff


def _two_runs(settings, fixtures_dir, tmp_path):
    """The synthetic pack, then the same pack with the security policy rewritten to say less, the network
    document removed and a new wireless standard added."""
    pack = tmp_path / "pack"
    shutil.copytree(fixtures_dir / "synthetic_acme", pack)
    before, _ = run_assessment(f"file://{pack}", settings, "default")
    (pack / "network_architecture.md").unlink()
    (pack / "security_policy.md").write_text("# Information security policy\n\nUnder review.\n")
    (pack / "wireless_standard.md").write_text(
        "# Wireless standard\n\nCorporate SSID uses WPA3-Enterprise with 802.1X and RADIUS. Guest Wi-Fi is isolated "
        "on its own VLAN with client isolation and a captive portal.\n"
    )
    after, _ = run_assessment(f"file://{pack}", settings, "default")
    return before, after


def test_diff_names_changed_verdicts_and_the_documents_behind_them(settings, fixtures_dir, tmp_path):
    before, after = _two_runs(settings, fixtures_dir, tmp_path)
    diff = diff_reports(before, after)
    assert (diff.baseline, diff.current) == (before.id, after.id) and diff.comparable and not diff.caveats
    assert {(d.name, d.state) for d in diff.documents} == {
        ("network_architecture.md", "removed"),
        ("security_policy.md", "changed"),
        ("wireless_standard.md", "added"),
    }
    assert diff.overall_score_after < diff.overall_score_before and diff.regressed > 0
    total = sum(len(p.checks) for d in after.domains for p in d.pillars)
    assert diff.improved + diff.regressed + diff.unchanged + sum(c.direction == "changed" for c in diff.checks) == total
    regressed = [c for c in diff.checks if c.direction == "regressed"]
    # every regression points at a document that went away or changed: that is "the documents that changed them"
    assert all(c.evidence_lost for c in regressed)
    assert all(d.state in ("removed", "changed") for c in regressed for d in c.evidence_lost), regressed
    lost = {d.name for c in regressed for d in c.evidence_lost}
    assert lost == {"network_architecture.md", "security_policy.md"}
    assert all(c.points_delta < 0 for c in regressed)
    md = render_diff(diff)
    assert f"between run {before.id} and run {after.id}" in md and "## Regressed" in md
    assert "- **removed** (1): network_architecture.md" in md and "security_policy.md (changed)" in md
    assert "Under review" not in md  # names, statuses and numbers only


def test_identical_runs_have_nothing_to_report(settings, fixtures_dir):
    a, _ = run_assessment(f"file://{fixtures_dir / 'synthetic_acme'}", settings, "default")
    b, _ = run_assessment(f"file://{fixtures_dir / 'synthetic_acme'}", settings, "default")
    diff = diff_reports(a, b)
    assert not diff.checks and not diff.documents and diff.comparable
    assert "The two runs read the same documents." in render_diff(diff)


def test_runs_that_are_not_like_for_like_say_so(settings, fixtures_dir):
    a, _ = run_assessment(f"file://{fixtures_dir / 'synthetic_acme'}", settings, "default")
    b, _ = run_assessment(f"file://{fixtures_dir / 'synthetic_acme'}", settings, "security_only")
    diff = diff_reports(a, b)
    assert not diff.comparable and "different profiles (default then security_only)" in diff.caveats[0]
    gone = [c for c in diff.checks if c.after is None]
    assert gone and all(c.direction == "changed" and c.before is not None for c in gone)
    assert any(d.score_after is None for d in diff.domains)
    assert "not like for like" in render_diff(diff)
    older = a.model_copy(update={"tool_version": "0.1.0"})
    assert any("tool versions (0.1.0 then" in c for c in diff_reports(older, a).caveats)


def test_a_model_verdict_is_marked(settings, fixtures_dir):
    from readiness.adapters.llm.mock import MockLLM

    a, _ = run_assessment(f"file://{fixtures_dir / 'synthetic_acme'}", settings, "security_only")
    verdict = {"check_id": "NS-PER-01", "status": "not_met", "confidence": 0.9, "rationale": "x"}
    judged = settings.model_copy(update={"use_llm_judge": True})
    b, _ = run_assessment(
        f"file://{fixtures_dir / 'synthetic_acme'}",
        judged,
        "security_only",
        llm=MockLLM(canned={"JudgeBatch": {"verdicts": [verdict]}}),
    )
    diff = diff_reports(a, b)
    change = next(c for c in diff.checks if c.check_id == "NS-PER-01")
    assert change.after == CheckStatus.NOT_MET and change.judged_by == "llm" and change.direction == "regressed"
    assert not diff.comparable and "different judges (none then mock)" in diff.caveats[0]
    assert "FAIL (model verdict)" in render_diff(diff)


def test_api_and_cli(settings, fixtures_dir, tmp_path):
    from readiness import cli
    from readiness.api import app as api

    before, after = _two_runs(settings, fixtures_dir, tmp_path)
    ws = settings.workspace_dir / "test"
    res = CliRunner().invoke(cli.app, ["diff", str(ws / before.id / "report.json"), str(ws / after.id / "report.json")])
    assert res.exit_code == 0 and "## Regressed" in res.output

    api.app.dependency_overrides[api.settings_dep] = lambda: settings
    try:
        client = TestClient(api.app)
        pack = fixtures_dir / "synthetic_acme"
        one = client.post("/assessments", json={"source_uri": f"file://{pack}"}).json()["id"]
        two = client.post("/assessments", json={"source_uri": f"file://{pack}", "profile": "security_only"}).json()[
            "id"
        ]
        r = client.get(f"/assessments/{two}/diff/{one}")
        assert r.status_code == 200 and (r.json()["baseline"], r.json()["current"]) == (one, two)
        assert r.json()["comparable"] is False
        md = client.get(f"/assessments/{two}/diff/{one}", params={"format": "md"})
        assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
        assert client.get(f"/assessments/{two}/diff/000000000000").status_code == 404
        assert client.get(f"/assessments/{two}/diff/..%2F..%2Fetc").status_code == 404
    finally:
        api.app.dependency_overrides.clear()


def test_another_tenants_run_cannot_be_compared(settings, fixtures_dir):
    from readiness.api import app as api

    tenants = settings.model_copy(update={"auth_disabled": False, "tenant_tokens": {"a": "token-a", "b": "token-b"}})
    api.app.dependency_overrides[api.settings_dep] = lambda: tenants
    try:
        client = TestClient(api.app)
        body = {"source_uri": f"file://{fixtures_dir / 'synthetic_acme'}"}
        a = client.post("/assessments", json=body, headers={"Authorization": "Bearer token-a"}).json()["id"]
        b = client.post("/assessments", json=body, headers={"Authorization": "Bearer token-b"}).json()["id"]
        own = client.get(f"/assessments/{a}/diff/{a}", headers={"Authorization": "Bearer token-a"})
        assert own.status_code == 200
        for path in (f"/assessments/{a}/diff/{b}", f"/assessments/{b}/diff/{a}"):
            assert client.get(path, headers={"Authorization": "Bearer token-a"}).status_code == 404
    finally:
        api.app.dependency_overrides.clear()
