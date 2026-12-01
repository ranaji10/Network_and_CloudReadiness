"""Loads scoring profiles and domain definitions from config/ (YAML). Validated with pydantic so a
typo in configuration fails fast with a readable message rather than silently skewing a score."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from readiness.models import DocClass

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class CheckDef(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt field is an error, not silently ignored
    id: str
    title: str
    points: float = 5
    ccm: list[str] = []
    signals: list[str] = []
    strong_signals: list[str] = []
    negative_signals: list[str] = []
    doc_classes: list[str] = []
    # What the check asks for (SCR-11). `control`: something that operates (MFA is enforced, backups are
    # tested); a weakness the documents state next to it holds the check at PARTIAL. `artefact`: a document
    # or register that must exist (an inventory, a classification register, a cost baseline); the weaknesses
    # such a register lists are its content, not a defect of the register, so they are reported but do not
    # lower the verdict.
    asks_for: Literal["control", "artefact"] = "control"
    question: str = ""
    tags: list[str] = []


class PillarDef(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt field is an error, not silently ignored
    id: str
    name: str
    weight: float
    description: str = ""
    # Home document classes of the pillar's checks (SCR-11): the kinds of document that *describe* these
    # controls. A check without its own `doc_classes` inherits these. Evidence found only outside a check's
    # home classes is a mention, not evidence (ProfileRules.outside_home_docs).
    doc_classes: list[str] = []
    checks: list[CheckDef]

    @model_validator(mode="after")
    def _home_classes(self) -> PillarDef:
        known = {c.value for c in DocClass}
        for owner, classes in [(self.id, self.doc_classes)] + [(c.id, c.doc_classes) for c in self.checks]:
            unknown = sorted(set(classes) - known)
            if unknown:
                raise ValueError(f"{owner}: unknown doc_classes {unknown}; known classes: {sorted(known)}")
        for c in self.checks:
            if not c.doc_classes:
                c.doc_classes = list(self.doc_classes)
        return self

    @property
    def max_points(self) -> float:
        return sum(c.points for c in self.checks)


class DomainDef(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt field is an error, not silently ignored
    id: str
    name: str
    version: str = "1"
    description: str = ""
    pillars: list[PillarDef]

    @model_validator(mode="after")
    def _unique_ids(self) -> DomainDef:
        ids = [c.id for p in self.pillars for c in p.checks]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"duplicate check ids in domain {self.id}: {sorted(dupes)}")
        return self


class DomainWeight(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt field is an error, not silently ignored
    id: str
    weight: float


class ProfileRules(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt field is an error, not silently ignored
    met_min_signals: int = 2
    partial_points_ratio: float = 0.5
    negative_overrides: bool = True
    # SCR-11. An explicit negative statement ("without MFA") next to solid evidence of the control in its home
    # documents (enough signals to PASS) describes an exception, not an absent control: the check is PARTIAL.
    # `not_met` restores the first engine's behaviour, where any negative statement meant FAIL.
    negative_with_evidence: Literal["partial", "not_met"] = "partial"
    # SCR-11. What a check gets when its signals are found only in documents outside its home classes (a VPN
    # product in a licence sheet): `no_evidence` (the default: the check stays NO EVIDENCE and becomes a discovery
    # question, the mentions are still listed), `partial`, or `full` (the pre-SCR-11 behaviour: counted like
    # any other evidence).
    outside_home_docs: Literal["no_evidence", "partial", "full"] = "no_evidence"
    # SCR-11. The same, when the pack holds no home document for the check at all (a start-up with one technical
    # note, a pack without any network document). There is then nothing better to weigh the mention against,
    # so by default it counts as weak evidence: at most PARTIAL, whatever the number of signals.
    without_home_docs: Literal["no_evidence", "partial", "full"] = "partial"
    # SCR-11. A check that would PASS is held at PARTIAL when its home documents state at least this many
    # weaknesses next to its signals (config/gap_language.yaml). 0 switches the rule off.
    stated_gap_min_hits: int = 1
    llm_override_min_confidence: float = 0.6
    dedupe_by_product: bool = True  # merge actions whose preferred option shares a product family (REC-06)
    # REC-04: drop catalog options whose indicative monthly cost band is above this one (none < low < medium
    # < high). Unset (the default) keeps every option. An action that loses all its options is kept and says so.
    max_cost_band: Literal["none", "low", "medium", "high"] | None = None


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt field is an error, not silently ignored
    id: str
    name: str
    version: str = "1"
    description: str = ""
    domains: list[DomainWeight]
    thresholds: dict[str, float] = Field(
        default_factory=lambda: {"high_confidence_coverage": 70.0, "grade_a": 85.0, "grade_b": 70.0, "grade_c": 50.0}
    )
    rules: ProfileRules = ProfileRules()
    target_providers: list[str] = ["gcp", "aws", "oss"]
    max_recommendations: int = 40
    migration_waves: bool = False  # derive migration waves from inventory documents (config/recommendations/waves.yaml)
    # Optional per-profile emphasis inside a domain: {domain_id: {pillar_id: weight}}. Pillars not listed
    # keep the weight from config/scoring/<domain>.yaml. Lets an industry profile stress, say, audit
    # logging or data protection without forking the domain definition.
    pillar_weight_overrides: dict[str, dict[str, float]] = {}

    @model_validator(mode="after")
    def _overrides_are_consistent(self) -> Profile:
        listed = {d.id for d in self.domains}
        for dom_id, pillars in self.pillar_weight_overrides.items():
            if dom_id not in listed:
                raise ValueError(
                    f"profile {self.id}: pillar_weight_overrides names domain '{dom_id}' which is not in domains "
                    f"{sorted(listed)}"
                )
            for pid, w in pillars.items():
                if w <= 0:
                    raise ValueError(f"profile {self.id}: pillar weight override {dom_id}.{pid} must be > 0, got {w}")
        return self


class GapLanguage(BaseModel):
    """config/gap_language.yaml: how a document says that a control is weak (SCR-11)."""

    model_config = ConfigDict(extra="forbid")
    version: str = "1"
    window_chars: int = Field(default=160, ge=20, le=1000)
    max_occurrences_per_signal: int = Field(default=40, ge=1)
    phrases: list[str] = []

    @model_validator(mode="after")
    def _compile(self) -> GapLanguage:
        for phrase in self.phrases:
            try:
                re.compile(phrase)
            except re.error as exc:
                raise ValueError(f"invalid gap phrase {phrase!r}: {exc}") from exc
        return self


def load_gap_language(config_dir: Path) -> GapLanguage:
    """An absent file means no gap detection (the rule engine then behaves as before SCR-11 in that respect)."""
    path = config_dir / "gap_language.yaml"
    if not path.exists():
        return GapLanguage()
    return GapLanguage.model_validate(yaml.safe_load(path.read_text()) or {})


def load_profile(config_dir: Path, profile_id: str) -> Profile:
    if not _ID_RE.match(profile_id):  # an id comes from a request body: it names a file, it is never a path
        raise FileNotFoundError(f"Unknown profile '{profile_id[:64]}'")
    path = config_dir / "profiles" / f"{profile_id}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Unknown profile '{profile_id}' (expected {path})")
    return Profile.model_validate(yaml.safe_load(path.read_text()))


def list_profiles(config_dir: Path) -> list[Profile]:
    return [
        Profile.model_validate(yaml.safe_load(p.read_text())) for p in sorted((config_dir / "profiles").glob("*.yaml"))
    ]


def load_domain(config_dir: Path, domain_id: str) -> DomainDef:
    if not _ID_RE.match(domain_id):
        raise FileNotFoundError(f"Unknown scoring domain '{domain_id[:64]}'")
    path = config_dir / "scoring" / f"{domain_id}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Unknown scoring domain '{domain_id}' (expected {path})")
    return DomainDef.model_validate(yaml.safe_load(path.read_text()))


def apply_pillar_weight_overrides(domain: DomainDef, overrides: dict[str, float]) -> DomainDef:
    """Returns a copy of ``domain`` with the listed pillar weights replaced. Unknown pillar ids are an
    error so a typo in a profile fails at load time instead of silently keeping the default weight."""
    known = {p.id for p in domain.pillars}
    unknown = sorted(set(overrides) - known)
    if unknown:
        raise ValueError(
            f"pillar_weight_overrides for domain '{domain.id}' names unknown pillar(s) {unknown}; "
            f"known pillars: {sorted(known)}"
        )
    pillars = [p.model_copy(update={"weight": overrides.get(p.id, p.weight)}) for p in domain.pillars]
    return domain.model_copy(update={"pillars": pillars})


def load_domains(config_dir: Path, profile: Profile) -> list[DomainDef]:
    """Loads every domain the profile lists, with the profile's pillar weight overrides applied. This is
    the one place overrides are resolved, so scoring, recommendations and the report all see them."""
    domains: list[DomainDef] = []
    for d in profile.domains:
        dom = load_domain(config_dir, d.id)
        overrides = profile.pillar_weight_overrides.get(d.id)
        if overrides:
            dom = apply_pillar_weight_overrides(dom, overrides)
        domains.append(dom)
    return domains
