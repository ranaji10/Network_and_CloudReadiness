"""Agreement of an assessment with a human-written answer key (SCR-10).

An answer key (`tests/evals/realistic/<pack>/answer_key.yaml`) holds, for a document pack, the verdict a human
assessor gives every check and the weaknesses the documents state. `compare` says how far a report is from it.
Pure functions: no I/O beyond `load_answer_key`, no model call. Used by `scripts/eval_answer_key.py`, by
`tests/evals/test_realistic.py` and by the provider comparison (LLM-07), which runs the same pack through each
model judge and reads the same numbers.

The numbers, and why these ones:
* `exact`: checks where the report's verdict equals the key's.
* `over_claims`: the report is more favourable than the key (PASS where the key says PARTIAL). The costly
  error: a client is told a control is fine when their own documents say otherwise.
* `under_claims`: the report is less favourable. Cheaper: the analyst is sent to look, and finds it fine.
* `weaknesses_surfaced`: of the checks the key holds below `met`, those where the report either agrees the
  check is not `met` or lists at least one stated weakness. The Gate A exit criterion."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from readiness.models import AssessmentReport, CheckStatus

# How favourable a verdict is. `unknown` ranks with `not_met`: neither gives the client credit.
_RANK = {CheckStatus.NOT_MET: 0, CheckStatus.UNKNOWN: 0, CheckStatus.PARTIAL: 1, CheckStatus.MET: 2}


class KeyCheck(BaseModel):
    status: CheckStatus
    confidence: str = "medium"
    rationale: str = ""
    stated_gaps: list[str] = []
    documents: list[str] = []


class AnswerKey(BaseModel):
    pack: str
    profile: str = "default"
    written: str = ""
    documents_in_pack: int = 0
    checks: dict[str, KeyCheck]


class Disagreement(BaseModel):
    check_id: str
    title: str
    key: CheckStatus
    report: CheckStatus
    judged_by: str
    key_confidence: str
    direction: str  # over | under | other


class Agreement(BaseModel):
    pack: str
    checks: int
    exact: int
    over_claims: int
    under_claims: int
    weaknesses_expected: int
    weaknesses_surfaced: int
    judged_by_llm: int
    confusion: dict[str, int]  # "<key status>-><report status>" -> count
    by_domain: dict[str, dict[str, int]]
    disagreements: list[Disagreement]

    @property
    def exact_ratio(self) -> float:
        return self.exact / self.checks if self.checks else 0.0

    @property
    def weakness_ratio(self) -> float:
        return self.weaknesses_surfaced / self.weaknesses_expected if self.weaknesses_expected else 1.0


def load_answer_key(path: Path) -> AnswerKey:
    return AnswerKey.model_validate(yaml.safe_load(path.read_text()))


def compare(report: AssessmentReport, key: AnswerKey) -> Agreement:
    """Agreement of `report` with `key`. Raises when the key names a check the report does not have, or misses
    one the report has: a key for another check set proves nothing."""
    results = {c.check_id: c for d in report.domains for p in d.pillars for c in p.checks}
    missing, extra = sorted(set(key.checks) - set(results)), sorted(set(results) - set(key.checks))
    if missing or extra:
        raise ValueError(f"answer key and report cover different checks (key only: {missing}; report only: {extra})")
    confusion: dict[str, int] = {}
    by_domain: dict[str, dict[str, int]] = {}
    out: list[Disagreement] = []
    exact = over = under = expected = surfaced = llm = 0
    for check_id, want in key.checks.items():
        got = results[check_id]
        cell = f"{want.status.value}->{got.status.value}"
        confusion[cell] = confusion.get(cell, 0) + 1
        dom = by_domain.setdefault(got.domain_id, {"checks": 0, "exact": 0, "over_claims": 0, "under_claims": 0})
        dom["checks"] += 1
        llm += got.judged_by == "llm"
        if want.status != CheckStatus.MET:
            expected += 1
            surfaced += got.status != CheckStatus.MET or got.stated_gaps > 0
        if got.status == want.status:
            exact += 1
            dom["exact"] += 1
            continue
        direction = "other"
        if _RANK[got.status] > _RANK[want.status]:
            direction = "over"
            over += 1
            dom["over_claims"] += 1
        elif _RANK[got.status] < _RANK[want.status]:
            direction = "under"
            under += 1
            dom["under_claims"] += 1
        out.append(
            Disagreement(
                check_id=check_id,
                title=got.title,
                key=want.status,
                report=got.status,
                judged_by=got.judged_by,
                key_confidence=want.confidence,
                direction=direction,
            )
        )
    return Agreement(
        pack=key.pack,
        checks=len(key.checks),
        exact=exact,
        over_claims=over,
        under_claims=under,
        weaknesses_expected=expected,
        weaknesses_surfaced=surfaced,
        judged_by_llm=llm,
        confusion=dict(sorted(confusion.items())),
        by_domain=by_domain,
        disagreements=out,
    )


def summary(agreement: Agreement, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Flat numbers for a table or a JSON line (one per provider in the LLM-07 comparison)."""
    row: dict[str, Any] = {
        "pack": agreement.pack,
        "checks": agreement.checks,
        "exact": agreement.exact,
        "exact_pct": round(100 * agreement.exact_ratio, 1),
        "over_claims": agreement.over_claims,
        "under_claims": agreement.under_claims,
        "weaknesses_surfaced_pct": round(100 * agreement.weakness_ratio, 1),
        "judged_by_llm": agreement.judged_by_llm,
    }
    row.update(extra or {})
    return row
