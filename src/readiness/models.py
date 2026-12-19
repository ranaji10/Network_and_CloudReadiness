"""Domain models shared by every layer. Keep these provider-neutral and serialisable."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(UTC)


class DocClass(StrEnum):
    """Coarse document classes. Used for sufficiency (coverage) scoring and for skipping noise."""

    ARCHITECTURE = "architecture"
    NETWORK = "network"
    SECURITY_POLICY = "security_policy"
    COMPLIANCE_AUDIT = "compliance_audit"
    INVENTORY = "inventory"
    DATA_STORAGE = "data_storage"
    IDENTITY = "identity"
    BACKUP_DR = "backup_dr"
    CONTRACT_LICENSE = "contract_license"
    AI_ML = "ai_ml"
    OPERATIONS = "operations"
    QUESTIONNAIRE = "questionnaire"  # answers to discovery questions (AGT-03); searched by every check
    IRRELEVANT = "irrelevant"


class DocumentRef(BaseModel):
    """Pointer to a source document. Never carries content; content stays in ExtractedDocument."""

    id: str
    name: str
    uri: str
    source: str  # local | gcs | s3 | gdrive
    mime: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None

    @staticmethod
    def make_id(uri: str) -> str:
        return hashlib.sha256(uri.encode()).hexdigest()[:16]


class ExtractedDocument(BaseModel):
    ref: DocumentRef
    text: str
    classification: DocClass = DocClass.IRRELEVANT
    # Every class the document belongs to, the primary one first (ING-10). Empty means "just `classification`".
    # A consolidated document is home evidence for several kinds of check; see scoring/engine.py.
    classes: list[DocClass] = []
    classification_confidence: float = 0.0
    truncated: bool = False
    extraction_error: str | None = None
    answers: int = 0  # questionnaire answers carried by this document (AGT-03); 0 for client documents
    ocr_pages: int = 0  # pages or image frames whose text came from local OCR (ING-08); 0 for text documents

    @property
    def is_relevant(self) -> bool:
        return self.classification != DocClass.IRRELEVANT and bool(self.text.strip())

    @property
    def all_classes(self) -> list[DocClass]:
        return self.classes or [self.classification]


class CheckStatus(StrEnum):
    MET = "met"
    PARTIAL = "partial"
    NOT_MET = "not_met"
    UNKNOWN = "unknown"  # no evidence either way -> drives discovery questions, not blame


class Evidence(BaseModel):
    doc_id: str
    doc_name: str
    snippet: str = ""  # empty unless settings.include_evidence_snippets
    signal: str
    # signal: found in a document that describes this kind of control; mention: found only in a document that
    # does not (a product name in a licence sheet); gap: a weakness the documents state next to the signal
    # (`gap` then names the configured phrase, never document text); negative: an explicit "control absent".
    kind: Literal["signal", "mention", "gap", "negative"] = "signal"
    gap: str = ""


class CheckResult(BaseModel):
    check_id: str
    title: str
    pillar_id: str
    domain_id: str
    status: CheckStatus
    points: float
    max_points: float
    confidence: float = Field(ge=0, le=1)
    evidence: list[Evidence] = []
    rationale: str = ""
    ccm_controls: list[str] = []
    judged_by: str = "rules"  # rules | llm
    stated_gaps: int = 0  # weaknesses the documents state next to this control's signals (SCR-11)


class PillarScore(BaseModel):
    pillar_id: str
    name: str
    weight: float
    points: float
    max_points: float
    coverage: float  # 0..1 fraction of checks with any evidence
    checks: list[CheckResult]

    @property
    def ratio(self) -> float:
        return self.points / self.max_points if self.max_points else 0.0


class DomainScore(BaseModel):
    domain_id: str
    name: str
    score: float  # 0..100 posture
    coverage: float  # 0..100 evidence coverage (the V1 "confidence score" concept)
    grade: str
    pillars: list[PillarScore]
    thresholds: dict[str, float] = {}


CostBand = Literal["none", "low", "medium", "high"]
COST_BAND_RANK: dict[str, int] = {"none": 0, "low": 1, "medium": 2, "high": 3}


class RecommendationOption(BaseModel):
    provider: str  # gcp | aws | oss | process
    product: str
    note: str = ""
    url: str | None = None
    family: str = ""  # product family tag; options sharing provider+family close several checks with one rollout
    # REC-04: indicative incremental monthly run cost for a mid-sized organisation (roughly 200 to 2,000 staff),
    # excluding implementation effort. none = no recurring cost, low < ~500 USD/month, medium ~500-5,000,
    # high > ~5,000. Indicative only; varies by region and usage; never a quote. Semantics and the rule set
    # live in the header of config/recommendations/catalog.yaml.
    cost_band: CostBand | None = None


class Recommendation(BaseModel):
    id: str
    check_id: str  # primary check (the highest-priority member when several were merged)
    domain_id: str
    pillar_id: str
    title: str
    rationale: str
    priority: float  # higher first
    effort: str  # S | M | L
    impact: str  # low | medium | high
    kind: str  # action | discovery
    options: list[RecommendationOption] = []
    caiq_questions: list[str] = []
    ccm_controls: list[str] = []
    family: str = ""  # `<provider>:<family>` of the preferred option; empty for discovery items
    closes_check_ids: list[str] = []  # every check this action closes (actions only; includes check_id)
    closes_titles: list[str] = []  # check titles in the same order, for rendering


class LLMUsage(BaseModel):
    """Token usage of one or more model calls. Numbers only, never content (it ends up in audit logs)."""

    provider: str
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    # Prompt-cache accounting (LLM-06): tokens written to and served from the provider's prompt cache,
    # reported separately from `input_tokens` the way the Anthropic API does; 0 when the provider has no cache.
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    calls: int = 1

    def add(self, other: LLMUsage) -> LLMUsage:
        return LLMUsage(
            provider=self.provider or other.provider,
            model=self.model or other.model,
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
            cache_creation_input_tokens=self.cache_creation_input_tokens + other.cache_creation_input_tokens,
            cache_read_input_tokens=self.cache_read_input_tokens + other.cache_read_input_tokens,
            calls=self.calls + other.calls,
        )


class RedactionSummary(BaseModel):
    mode: str
    counts: dict[str, int] = {}
    share_safe: bool = False  # mask mode, no snippets, opaque document labels (GRD-09)
    engagement_terms: int = 0  # how many operator-supplied names and patterns were in force (GRD-13); never the names


class WaveSystem(BaseModel):
    """One inventory row placed in a migration wave. `system` is the first cell of the redacted row (a
    pseudonym such as `<host-01>` when the row named a host); `reason` is the configured signal that matched,
    never document text."""

    system: str
    reason: str
    source_doc: str  # document name as it appears in AssessmentReport.documents


class MigrationWave(BaseModel):
    id: str
    name: str
    order: int
    description: str = ""
    count: int = 0  # all rows placed in this wave
    systems: list[WaveSystem] = []  # at most `MigrationWavePlan.max_rows_per_wave` of them


class MigrationWavePlan(BaseModel):
    """Migration waves derived from inventory documents (REC-05). Present only when the profile enables
    `migration_waves`; `inventory_documents` is empty when no document was classified as inventory."""

    waves: list[MigrationWave]
    inventory_documents: list[str] = []
    total_systems: int = 0
    default_wave: str
    max_rows_per_wave: int


class RequestedDocumentItem(BaseModel):
    """One document of the request checklist (REC-08) and whether the pack holds it."""

    id: str
    title: str
    area: str
    status: Literal["found", "likely", "missing"]
    documents: list[str] = []  # names of the pack documents that matched, as this run may show them
    contains: str = ""  # what the document should hold; shown for the missing ones


class RequestedDocuments(BaseModel):
    items: list[RequestedDocumentItem]
    expected: int
    found: int
    likely: int
    missing: int


class AssessmentReport(BaseModel):
    id: str
    tenant_id: str
    created_at: datetime = Field(default_factory=utcnow)
    profile: str
    profile_version: str
    tool_version: str
    documents: list[DocumentRef]
    document_classes: dict[str, str] = {}
    domains: list[DomainScore]
    overall_score: float
    overall_coverage: float
    recommendations: list[Recommendation]
    redaction: RedactionSummary
    llm_provider: str
    migration_waves: MigrationWavePlan | None = None
    # Which of the documents we ask for are in the pack (REC-08). None when the deployment has no checklist.
    requested_documents: RequestedDocuments | None = None
    warnings: list[str] = []
    extra: dict[str, Any] = {}
