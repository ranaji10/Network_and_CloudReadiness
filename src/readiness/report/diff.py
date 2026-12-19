"""Run-to-run comparison (API-08): what moved the score between two assessments of the same client.

`diff_reports(baseline, current)` compares two stored reports and answers three questions:

* which checks changed verdict, and in which direction;
* which documents changed them: for every changed check, the documents that are evidence now and were not
  before, and the ones that were and no longer are, each marked `added`, `removed`, `changed` (same name,
  different content hash) or `same` (the document did not change: the scoring or the other evidence did);
* whether the two runs are comparable at all: a different profile, profile version or tool version means a
  verdict can move with no document changing, and the diff says so instead of letting the reader guess.

Pure functions over the report model. Documents are matched by name, which is all two runs share; a share-safe
report names its documents by content hash, so there a changed file shows as one removed and one added.
Nothing but names, ids, statuses and numbers enters the diff: no snippet, no rationale text."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from readiness.models import AssessmentReport, CheckResult, CheckStatus

_RANK = {CheckStatus.UNKNOWN: 0, CheckStatus.NOT_MET: 0, CheckStatus.PARTIAL: 1, CheckStatus.MET: 2}
DocumentState = Literal["added", "removed", "changed", "same"]


class DocumentChange(BaseModel):
    name: str
    state: DocumentState


class CheckChange(BaseModel):
    check_id: str
    title: str
    domain_id: str
    before: CheckStatus | None  # None: the check did not exist in the baseline run
    after: CheckStatus | None  # None: the check no longer exists
    points_delta: float
    direction: Literal["improved", "regressed", "changed"]
    judged_by: str = "rules"  # who gave the current verdict
    evidence_gained: list[DocumentChange] = []  # evidence for the check now, not before
    evidence_lost: list[DocumentChange] = []  # evidence before, not now


class DomainDelta(BaseModel):
    domain_id: str
    name: str
    score_before: float | None
    score_after: float | None
    coverage_before: float | None
    coverage_after: float | None


class ReportDiff(BaseModel):
    baseline: str  # run id of the earlier report
    current: str
    overall_score_before: float
    overall_score_after: float
    overall_coverage_before: float
    overall_coverage_after: float
    domains: list[DomainDelta]
    checks: list[CheckChange]  # only the checks whose verdict changed
    improved: int
    regressed: int
    unchanged: int
    documents: list[DocumentChange]  # every document that was added, removed or changed between the runs
    comparable: bool
    caveats: list[str] = []  # why a verdict may have moved without a document changing


def _checks(report: AssessmentReport) -> dict[str, CheckResult]:
    return {c.check_id: c for d in report.domains for p in d.pillars for c in p.checks}


def _document_states(baseline: AssessmentReport, current: AssessmentReport) -> dict[str, DocumentState]:
    before = {d.name: d.sha256 for d in baseline.documents}
    after = {d.name: d.sha256 for d in current.documents}
    states: dict[str, DocumentState] = {}
    for name in sorted(set(before) | set(after)):
        if name not in before:
            states[name] = "added"
        elif name not in after:
            states[name] = "removed"
        elif before[name] and after[name] and before[name] != after[name]:
            states[name] = "changed"
        else:
            states[name] = "same"
    return states


def diff_reports(baseline: AssessmentReport, current: AssessmentReport) -> ReportDiff:
    """What changed from `baseline` (the earlier run) to `current`."""
    states = _document_states(baseline, current)
    old, new = _checks(baseline), _checks(current)
    changes: list[CheckChange] = []
    unchanged = 0
    for check_id in list(new) + [c for c in old if c not in new]:
        a, b = old.get(check_id), new.get(check_id)
        if a is not None and b is not None and a.status == b.status:
            unchanged += 1
            continue
        ref = b or a
        assert ref is not None
        was = {e.doc_name for e in a.evidence} if a else set()
        now = {e.doc_name for e in b.evidence} if b else set()
        if a is None or b is None:
            direction: Literal["improved", "regressed", "changed"] = "changed"
        else:
            rank = _RANK[b.status] - _RANK[a.status]
            direction = "improved" if rank > 0 else "regressed" if rank < 0 else "changed"
        changes.append(
            CheckChange(
                check_id=check_id,
                title=ref.title,
                domain_id=ref.domain_id,
                before=a.status if a else None,
                after=b.status if b else None,
                points_delta=round((b.points if b else 0.0) - (a.points if a else 0.0), 2),
                direction=direction,
                judged_by=b.judged_by if b else "rules",
                evidence_gained=[DocumentChange(name=n, state=states.get(n, "same")) for n in sorted(now - was)],
                evidence_lost=[DocumentChange(name=n, state=states.get(n, "same")) for n in sorted(was - now)],
            )
        )
    by_id_old = {d.domain_id: d for d in baseline.domains}
    by_id_new = {d.domain_id: d for d in current.domains}
    domains = []
    for dom_id in list(by_id_new) + [d for d in by_id_old if d not in by_id_new]:
        da, db = by_id_old.get(dom_id), by_id_new.get(dom_id)
        named = db or da
        assert named is not None
        domains.append(
            DomainDelta(
                domain_id=dom_id,
                name=named.name,
                score_before=da.score if da else None,
                score_after=db.score if db else None,
                coverage_before=da.coverage if da else None,
                coverage_after=db.coverage if db else None,
            )
        )
    caveats: list[str] = []
    if baseline.profile != current.profile:
        caveats.append(f"different profiles ({baseline.profile} then {current.profile}): weights and checks differ")
    elif baseline.profile_version != current.profile_version:
        caveats.append(
            f"profile {current.profile} changed version ({baseline.profile_version} then "
            f"{current.profile_version}): weights or thresholds may have moved"
        )
    if baseline.tool_version != current.tool_version:
        caveats.append(
            f"different tool versions ({baseline.tool_version} then {current.tool_version}): scoring rules may differ"
        )
    if baseline.llm_provider != current.llm_provider:
        caveats.append(
            f"different judges ({baseline.llm_provider} then {current.llm_provider}): verdicts can move with no "
            "document changing"
        )
    if baseline.redaction.share_safe != current.redaction.share_safe:
        caveats.append("one run is share-safe and the other is not: documents cannot be matched by name")
    return ReportDiff(
        baseline=baseline.id,
        current=current.id,
        overall_score_before=baseline.overall_score,
        overall_score_after=current.overall_score,
        overall_coverage_before=baseline.overall_coverage,
        overall_coverage_after=current.overall_coverage,
        domains=domains,
        checks=changes,
        improved=sum(1 for c in changes if c.direction == "improved"),
        regressed=sum(1 for c in changes if c.direction == "regressed"),
        unchanged=unchanged,
        documents=[DocumentChange(name=n, state=s) for n, s in states.items() if s != "same"],
        comparable=not caveats,
        caveats=caveats,
    )


_STATUS = {
    CheckStatus.MET: "PASS",
    CheckStatus.PARTIAL: "PARTIAL",
    CheckStatus.NOT_MET: "FAIL",
    CheckStatus.UNKNOWN: "NO EVIDENCE",
    None: "-",
}


def _delta(before: float | None, after: float | None, unit: str = "") -> str:
    if before is None or after is None:
        return f"{'-' if before is None else f'{before:.0f}{unit}'} -> {'-' if after is None else f'{after:.0f}{unit}'}"
    return f"{before:.0f}{unit} -> {after:.0f}{unit} ({after - before:+.0f})"


def _docs(changes: list[DocumentChange]) -> str:
    return ", ".join(f"{c.name} ({c.state})" for c in changes) or "-"


def render_diff(diff: ReportDiff) -> str:
    """The comparison as Markdown, for an analyst or a client follow-up."""
    lines = [f"# What changed between run {diff.baseline} and run {diff.current}\n"]
    if diff.caveats:
        lines.append("> **Read with care: these two runs are not like for like.** " + "; ".join(diff.caveats) + ".\n")
    lines.append("| Area | Posture score | Evidence coverage |")
    lines.append("|---|---|---|")
    lines.append(
        f"| **Overall** | **{_delta(diff.overall_score_before, diff.overall_score_after)}** | "
        f"**{_delta(diff.overall_coverage_before, diff.overall_coverage_after, '%')}** |"
    )
    for d in diff.domains:
        lines.append(
            f"| {d.name} | {_delta(d.score_before, d.score_after)} | "
            f"{_delta(d.coverage_before, d.coverage_after, '%')} |"
        )
    lines.append(
        f"\n{diff.improved} check(s) improved, {diff.regressed} regressed, {diff.unchanged} kept their verdict.\n"
    )
    if diff.documents:
        lines.append("## Documents\n")
        for state in ("added", "removed", "changed"):
            names = [d.name for d in diff.documents if d.state == state]
            if names:
                lines.append(f"- **{state}** ({len(names)}): " + ", ".join(names))
        lines.append("")
    else:
        lines.append("The two runs read the same documents.\n")
    for direction, heading in (("improved", "Improved"), ("regressed", "Regressed"), ("changed", "Other changes")):
        rows = [c for c in diff.checks if c.direction == direction]
        if not rows:
            continue
        lines.append(f"## {heading}\n")
        lines.append("| Check | Before | After | Points | Evidence gained | Evidence lost |")
        lines.append("|---|---|---|---:|---|---|")
        for c in rows:
            judge = " (model verdict)" if c.judged_by == "llm" else ""
            lines.append(
                f"| {c.check_id} {c.title} | {_STATUS[c.before]} | {_STATUS[c.after]}{judge} | "
                f"{c.points_delta:+g} | {_docs(c.evidence_gained)} | {_docs(c.evidence_lost)} |"
            )
        lines.append("")
    return "\n".join(lines)
