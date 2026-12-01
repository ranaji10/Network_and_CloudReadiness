import pytest
from pydantic import ValidationError

from readiness.config import DEFAULT_CONFIG_DIR
from readiness.models import CheckStatus, DocClass, DocumentRef, ExtractedDocument
from readiness.scoring.engine import composite, evaluate_check, score_domain
from readiness.scoring.profiles import CheckDef, GapLanguage, PillarDef, load_domain, load_gap_language, load_profile

STRONG_POLICY = (
    "mfa sso okta siem splunk firewall waf ddos vlan dmz backup rpo rto tls 1.2 kms vpn zero trust bastion ids "
    "edr nessus patch management incident response tabletop least privilege rbac access review secret manager "
    "key rotation 802.1x guest wifi network diagram cidr redundant failover"
)


def _doc(name, text, cls=DocClass.NETWORK):
    return ExtractedDocument(
        ref=DocumentRef(id=name, name=name, uri=f"file:///{name}", source="local"),
        text=text,
        classification=cls,
    )


def test_evaluate_check_states():
    profile = load_profile(DEFAULT_CONFIG_DIR, "default")
    chk = CheckDef(
        id="X-1",
        title="t",
        signals=["firewall", "waf"],
        strong_signals=["next-generation firewall"],
        negative_signals=["no firewall"],
    )
    assert evaluate_check(chk, [_doc("a", "nothing here")], profile, False)[0] == CheckStatus.UNKNOWN
    assert evaluate_check(chk, [_doc("a", "we have a firewall")], profile, False)[0] == CheckStatus.PARTIAL
    assert evaluate_check(chk, [_doc("a", "firewall and waf")], profile, False)[0] == CheckStatus.MET
    assert evaluate_check(chk, [_doc("a", "a next-generation firewall")], profile, False)[0] == CheckStatus.MET
    assert (
        evaluate_check(chk, [_doc("a", "there is no firewall, only a waf")], profile, False)[0] == CheckStatus.NOT_MET
    )


def test_snippets_only_when_requested():
    profile = load_profile(DEFAULT_CONFIG_DIR, "default")
    chk = CheckDef(id="X-1", title="t", signals=["firewall"])
    ev = evaluate_check(chk, [_doc("a", "the firewall is here")], profile, False)[2]
    assert ev and ev[0].snippet == ""
    ev = evaluate_check(chk, [_doc("a", "the firewall is here")], profile, True)[2]
    assert "firewall" in ev[0].snippet


# --- SCR-11: home documents, mentions, stated gaps, artefact checks -------------------------------------------

GAPS = GapLanguage(phrases=["overdue", "without mfa", "not (been )?(reviewed|tested)"], window_chars=80)
VPN = CheckDef(
    id="X-VPN",
    title="Secure remote access with MFA",
    signals=["vpn", "ztna", "remote access"],
    negative_signals=["rdp exposed"],
    doc_classes=["network", "security_policy"],
)


def test_a_mention_outside_the_home_documents_is_not_evidence():
    profile = load_profile(DEFAULT_CONFIG_DIR, "default")
    licence = _doc(
        "licences.xlsx", "LIC-061 | Remote access | FortiClient EMS (VPN/ZTNA) | 1 | year", DocClass.CONTRACT_LICENSE
    )
    topology = _doc("topology.pdf", "Core switches and the WAN links between sites.", DocClass.NETWORK)
    status, _, ev, why, _ = evaluate_check(VPN, [licence, topology], profile, False, GAPS)
    assert status == CheckStatus.UNKNOWN and "mention is not evidence" in why
    assert ev and all(e.kind == "mention" for e in ev)
    design = _doc("remote_access_design.docx", "Staff connect through the VPN; ZTNA for contractors.", DocClass.NETWORK)
    assert evaluate_check(VPN, [licence, design], profile, False, GAPS)[0] == CheckStatus.MET
    # the two documented alternatives
    for mode, want in (("partial", CheckStatus.PARTIAL), ("full", CheckStatus.MET)):
        loose = profile.model_copy(update={"rules": profile.rules.model_copy(update={"outside_home_docs": mode})})
        assert evaluate_check(VPN, [licence, topology], loose, False, GAPS)[0] == want


def test_a_pack_without_any_home_document_gives_weak_evidence_at_most():
    profile = load_profile(DEFAULT_CONFIG_DIR, "default")
    notes = _doc("tech_notes.txt", "Everyone connects over the VPN; ZTNA is on the list.", DocClass.OPERATIONS)
    status, _, _, why, _ = evaluate_check(VPN, [notes], profile, False, GAPS)
    assert status == CheckStatus.PARTIAL and "No document of the expected kind" in why
    for mode, want in (("no_evidence", CheckStatus.UNKNOWN), ("full", CheckStatus.MET)):
        other = profile.model_copy(update={"rules": profile.rules.model_copy(update={"without_home_docs": mode})})
        assert evaluate_check(VPN, [notes], other, False, GAPS)[0] == want


def test_secondary_classes_make_a_consolidated_document_home_evidence():
    profile = load_profile(DEFAULT_CONFIG_DIR, "default")
    overview = _doc("it_overview.md", "Remote access is through the VPN and ZTNA.", DocClass.ARCHITECTURE)
    assert evaluate_check(VPN, [overview], profile, False, GAPS)[0] == CheckStatus.PARTIAL  # no home document
    overview.classes = [DocClass.ARCHITECTURE, DocClass.NETWORK]
    assert evaluate_check(VPN, [overview], profile, False, GAPS)[0] == CheckStatus.MET


def test_a_stated_weakness_holds_a_control_check_at_partial_and_is_listed():
    profile = load_profile(DEFAULT_CONFIG_DIR, "default")
    text = (
        "Remote access design. Staff use the VPN with ZTNA posture checks.\n\n"
        "Exceptions: three vendor VPN accounts operate without MFA until the contract ends.\n"
    )
    design = _doc("design.docx", text, DocClass.NETWORK)
    status, _, ev, why, n = evaluate_check(VPN, [design], profile, True, GAPS)
    assert status == CheckStatus.PARTIAL and n == 1 and "weakness" in why
    gap = [e for e in ev if e.kind == "gap"]
    assert len(gap) == 1 and gap[0].gap == "without mfa" and "vendor VPN accounts" in gap[0].snippet
    # the phrase must sit next to the signal: a weakness about something else, elsewhere, is not this check's
    far = _doc(
        "design.docx",
        "Staff use the VPN with ZTNA." + " filler" * 60 + " The badge audit is overdue.",
        DocClass.NETWORK,
    )
    assert evaluate_check(VPN, [far], profile, False, GAPS)[0] == CheckStatus.MET
    # without snippets the evidence still names the phrase, never the text
    ev = evaluate_check(VPN, [design], profile, False, GAPS)[2]
    assert [e.gap for e in ev if e.kind == "gap"] == ["without mfa"] and all(e.snippet == "" for e in ev)
    off = profile.model_copy(update={"rules": profile.rules.model_copy(update={"stated_gap_min_hits": 0})})
    assert evaluate_check(VPN, [design], off, False, GAPS)[0] == CheckStatus.MET


def test_artefact_checks_are_not_lowered_by_what_the_register_lists():
    profile = load_profile(DEFAULT_CONFIG_DIR, "default")
    inventory = CheckDef(
        id="X-INV",
        title="Server inventory exists",
        signals=["inventory", "os version", "vcpu"],
        doc_classes=["inventory"],
        asks_for="artefact",
    )
    doc = _doc(
        "server_inventory.csv",
        "inventory | os version | vcpu\nsrv-01 | os version RHEL 6 | patching overdue",
        DocClass.INVENTORY,
    )
    status, _, ev, _, n = evaluate_check(inventory, [doc], profile, False, GAPS)
    assert status == CheckStatus.MET and n == 1 and [e.gap for e in ev if e.kind == "gap"] == ["overdue"]
    as_control = inventory.model_copy(update={"asks_for": "control"})
    assert evaluate_check(as_control, [doc], profile, False, GAPS)[0] == CheckStatus.PARTIAL


def test_a_document_named_after_the_control_is_strong_evidence():
    profile = load_profile(DEFAULT_CONFIG_DIR, "default")
    chk = CheckDef(
        id="X-UTIL", title="Utilisation data", signals=["utilisation", "peak load"], doc_classes=["inventory"]
    )
    report = _doc("exports/AM-INV-002_Utilisation-Report_Summary.csv", "host,cpu_avg\nsrv-01,12", DocClass.INVENTORY)
    assert evaluate_check(chk, [report], profile, False, GAPS)[0] == CheckStatus.MET
    elsewhere = _doc("Utilisation-Report.csv", "host,cpu_avg\nsrv-01,12", DocClass.CONTRACT_LICENSE)
    cmdb = _doc("cmdb.csv", "host,os\nsrv-01,RHEL 9", DocClass.INVENTORY)
    assert evaluate_check(chk, [elsewhere, cmdb], profile, False, GAPS)[0] == CheckStatus.UNKNOWN


def test_a_negative_statement_beside_solid_evidence_is_an_exception_not_an_absent_control():
    profile = load_profile(DEFAULT_CONFIG_DIR, "default")
    mfa = CheckDef(
        id="X-MFA",
        title="MFA enforced",
        signals=["mfa", "fido2", "authenticator"],
        negative_signals=["without mfa", "no mfa"],
        doc_classes=["identity"],
    )
    standard = _doc("mfa_standard.docx", "MFA is enforced with FIDO2 keys for administrators.", DocClass.IDENTITY)
    exception = _doc("exceptions.xlsx", "EX-22 | Oracle EBS local authentication without MFA", DocClass.IDENTITY)
    status, _, ev, why, n = evaluate_check(mfa, [standard, exception], profile, False, GAPS)
    assert status == CheckStatus.PARTIAL and "absent somewhere" in why and n >= 1
    assert ev[0].kind == "negative"  # the negative statement leads the evidence
    # the negative statement alone, or with its own words as the only "evidence", is still a FAIL
    assert evaluate_check(mfa, [exception], profile, False, GAPS)[0] == CheckStatus.NOT_MET
    strict = profile.model_copy(
        update={"rules": profile.rules.model_copy(update={"negative_with_evidence": "not_met"})}
    )
    assert evaluate_check(mfa, [standard, exception], strict, False, GAPS)[0] == CheckStatus.NOT_MET


def test_every_shipped_check_has_home_classes_and_the_gap_language_loads():
    known = {c.value for c in DocClass}
    for domain_id in ("network_security", "cloud_readiness", "agentic_ai_readiness"):
        for pillar in load_domain(DEFAULT_CONFIG_DIR, domain_id).pillars:
            for check in pillar.checks:
                assert check.doc_classes and set(check.doc_classes) <= known, check.id
    gaps = load_gap_language(DEFAULT_CONFIG_DIR)
    assert len(gaps.phrases) > 20 and gaps.window_chars >= 80
    with pytest.raises(ValidationError, match="unknown doc_classes"):
        PillarDef(id="p", name="p", weight=1, doc_classes=["netwrok"], checks=[])
    with pytest.raises(ValidationError, match="invalid gap phrase"):
        GapLanguage(phrases=["(unclosed"])


def test_domain_scores_and_composite():
    profile = load_profile(DEFAULT_CONFIG_DIR, "default")
    dom = load_domain(DEFAULT_CONFIG_DIR, "network_security")
    empty = score_domain(dom, [], profile)
    assert empty.score == 0 and empty.coverage == 0 and empty.grade == "D"
    good = score_domain(
        dom,
        [_doc("p", STRONG_POLICY, DocClass.SECURITY_POLICY)],
        profile,
    )
    assert good.score > empty.score and good.coverage > 50
    s, c = composite([empty, good], profile)
    assert 0 <= s <= 100 and 0 <= c <= 100
