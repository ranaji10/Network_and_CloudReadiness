"""Keyword classifier for documents. Deterministic and cheap; an LLM classifier can refine it.

Two things decide a document's class (ING-10):

* the **title** (the file name, separators turned into spaces): what the author called the document is the
  best single clue, so a title hit counts `TITLE_WEIGHT` times a body hit. `_TITLE_RULES` adds words that only
  mean something in a title ("register", "plan", "export");
* the **body** (first 20,000 characters), where repeated keywords add up, capped per rule so that one
  repeated word (a firewall rule export says "allow" two thousand times) cannot drown the title.

A document also gets **secondary classes**: every class that scores at least `SECONDARY_RATIO` of the best
one. A consolidated "IT overview" is then home evidence for network, identity and backup checks alike, while
a licence sheet that merely lists a VPN product stays a contract document (SCR-11 uses this)."""

from __future__ import annotations

import re

from readiness.models import DocClass

TITLE_WEIGHT = 6.0  # one title hit is worth this many body hits of the same rule
SECONDARY_RATIO = 0.5  # a class scoring at least this share of the best class is a secondary class
BODY_HIT_CAP = 5  # hits of one rule counted in the body

# Each class: list of (regex, weight). Scores are summed; the best class wins if above threshold.
_RULES: dict[DocClass, list[tuple[str, float]]] = {
    DocClass.NETWORK: [
        (r"\b(vlan|subnet|cidr|firewall|vpn|bgp|ospf|router|switch|wan|lan|dmz|ids|ips|waf|ddos|nat)\b", 2),
        (r"\b(network (diagram|topology|architecture)|ip (plan|schema|address))\b", 4),
    ],
    DocClass.ARCHITECTURE: [
        (r"\b(architecture|topology|microservice|monolith|load balancer|kubernetes|gke|eks|cloud run)\b", 2),
        (r"\b(solution design|system design|hld|lld|reference architecture)\b", 4),
    ],
    DocClass.SECURITY_POLICY: [
        (r"\b(policy|standard|procedure|acceptable use|incident response|vulnerability management)\b", 2),
        (r"\b(information security policy|security baseline|hardening)\b", 4),
    ],
    DocClass.COMPLIANCE_AUDIT: [
        (r"\b(soc ?2|iso ?27001|pci[- ]dss|hipaa|gdpr|audit report|caiq|ccm|nist|cis benchmark)\b", 4),
    ],
    DocClass.INVENTORY: [
        (r"\b(inventory|asset (list|register)|cmdb|server list|vm list|hardware)\b", 3),
        (r"\b(cpu|ram|vcpu|hostname|serial number)\b", 1),
        # a table whose header row starts with a host/asset column and names sizing columns is an inventory
        # export, whatever the rows say (an inventory naturally mentions databases, storage and backups)
        (
            r"^\W*(hostname|host ?name|server ?name|asset ?(tag|name|id)|ci ?(name|id)|device ?name)\b"
            r"[^\n]*\b(v?cpu|ram|memory|os version|serial)\b",
            6,
        ),
    ],
    DocClass.DATA_STORAGE: [
        (r"\b(database|schema|postgres|mysql|oracle|sql server|mongodb|storage|nfs|smb|san|nas|iops)\b", 2),
    ],
    DocClass.IDENTITY: [
        (r"\b(active directory|okta|ldap|sso|saml|oidc|mfa|iam|rbac|identity provider|entra)\b", 3),
    ],
    DocClass.BACKUP_DR: [
        (r"\b(backup|restore|disaster recovery|rpo|rto|business continuity|snapshot|replication)\b", 3),
    ],
    DocClass.CONTRACT_LICENSE: [
        (r"\b(license|licence|enterprise agreement|software assurance|msa|sow|contract|subscription)\b", 3),
    ],
    DocClass.AI_ML: [
        (
            r"\b(llm|machine learning|ml pipeline|model registry|vector (db|database|store)|rag)\b",
            3,
        ),
        (
            r"\b(agent(ic)?|mlops|prompt)\b",
            3,
        ),
        (r"\b(vertex ai|bedrock|sagemaker|openai|gemini|anthropic|claude|embeddings)\b", 3),
    ],
    DocClass.OPERATIONS: [
        (r"\b(runbook|monitoring|logging|siem|observability|on-call|sre|change management|patching)\b", 3),
    ],
    # Answers to discovery questions (AGT-03). The pipeline recognises the stored document by its first
    # line and sets the class directly; this rule covers a copy that landed in an ordinary source folder.
    DocClass.QUESTIONNAIRE: [
        (r"\bquestionnaire answers\b", 10),
        (r"\bdiscovery questions? of assessment run\b", 10),
    ],
}
# Words that name a kind of document when they appear in its title. Matched against the title only.
_TITLE_RULES: dict[DocClass, list[tuple[str, float]]] = {
    DocClass.NETWORK: [
        (r"\b(network|firewall|wan|lan|wi-?fi|wireless|remote access|internet edge|connectivity|dns)\b", 3),
        (r"\b(ip address|cidr|rule ?set|topology)\b", 3),
    ],
    DocClass.ARCHITECTURE: [
        (r"\b(high.level design|low.level design|hld|lld|architecture|api catalogue|api catalog|gateway design)\b", 3),
    ],
    DocClass.SECURITY_POLICY: [
        (r"\b(security policy|hardening|baseline|build standard|incident response|vulnerability|patching)\b", 3),
        (r"\b(access review|acceptable use)\b", 2),
    ],
    DocClass.COMPLIANCE_AUDIT: [
        (r"\b(certificate of|attestation|statement of applicability|soa|audit|compliance|regulatory|obligations)\b", 3),
        (r"\b(security questionnaire|caiq|ccm)\b", 3),
    ],
    DocClass.INVENTORY: [
        (r"\b(inventory|cmdb|portfolio|utili[sz]ation|capacity report|asset register)\b", 3),
    ],
    DocClass.DATA_STORAGE: [
        (r"\b(database|storage|file share|data classification|data platform|data catalogue|data catalog)\b", 3),
    ],
    DocClass.IDENTITY: [
        (r"\b(identity|mfa|privileged access|service account|secrets register|single sign.on)\b", 3),
    ],
    DocClass.BACKUP_DR: [
        (r"\b(backup|disaster recovery|dr plan|business continuity|restore test)\b", 3),
    ],
    DocClass.CONTRACT_LICENSE: [
        (r"\b(licen[cs]e|agreements?|contracts?|cost baseline|tco|cost governance|finops|budget)\b", 3),
    ],
    DocClass.AI_ML: [
        (r"\b(ai|artificial intelligence|responsible ai|agents?|llm|machine learning|dpia)\b", 3),
        (r"\b(model (and agent )?(inventory|provider|card|registry))\b", 3),
    ],
    DocClass.OPERATIONS: [
        (r"\b(runbooks?|monitoring|logging|siem|change management|ci cd|iac|skills|change plan|operations)\b", 3),
    ],
}
_NOISE = [
    (r"\b(meeting (minutes|notes)|agenda|invoice|receipt|marketing|newsletter|press release)\b", 4),
]
_COMPILED = {k: [(re.compile(p, re.I | re.M), w) for p, w in v] for k, v in _RULES.items()}
_TITLE_COMPILED = {k: [(re.compile(p, re.I), w) for p, w in v] for k, v in _TITLE_RULES.items()}
_NOISE_C = [(re.compile(p, re.I | re.M), w) for p, w in _NOISE]
_NAME_SEPARATORS = re.compile(r"[_\-./\\]+")
_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,5}$")


def _title(name: str) -> str:
    """`03_Security/AM-NET-003_Firewall-Rule-Set_v2.xlsx` -> `03 security am net 003 firewall rule set v2`."""
    return _NAME_SEPARATORS.sub(" ", _EXTENSION.sub("", name)).lower()


def class_scores(name: str, text: str) -> tuple[dict[DocClass, float], float]:
    """(score per class, noise score). Exposed for tests and for tuning."""
    title = _title(name)
    body = text[:20000].lower()
    scores: dict[DocClass, float] = {}
    for cls, rules in _COMPILED.items():
        s = 0.0
        for rx, w in rules:
            s += w * min(len(rx.findall(body)), BODY_HIT_CAP)
            s += w * TITLE_WEIGHT * min(len(rx.findall(title)), 2)
        for rx, w in _TITLE_COMPILED.get(cls, []):
            s += w * TITLE_WEIGHT * min(len(rx.findall(title)), 2)
        scores[cls] = s
    sample = title + "\n" + body
    noise = sum(w * min(len(rx.findall(sample)), BODY_HIT_CAP) for rx, w in _NOISE_C)
    return scores, noise


def classify_all(name: str, text: str, threshold: float = 4.0) -> tuple[list[DocClass], float]:
    """Every class the document belongs to, the primary class first, and the confidence in the primary one.
    `[IRRELEVANT]` when nothing reaches the threshold or noise words outweigh the best class."""
    scores, noise = class_scores(name, text)
    best = max(scores, key=lambda k: scores[k])
    best_score = scores[best]
    if best_score < threshold or noise > best_score:
        return [DocClass.IRRELEVANT], min(1.0, noise / 20) if noise else 0.2
    total = sum(scores.values()) or 1.0
    floor = max(threshold, SECONDARY_RATIO * best_score)
    secondary = sorted((c for c in scores if c != best and scores[c] >= floor), key=lambda c: (-scores[c], c.value))
    return [best, *secondary], round(min(1.0, best_score / total + 0.3), 2)


def classify(name: str, text: str, threshold: float = 4.0) -> tuple[DocClass, float]:
    classes, confidence = classify_all(name, text, threshold)
    return classes[0], confidence


# ---------------------------------------------------------------------------
# Optional LLM refinement (READINESS_USE_LLM_CLASSIFIER=true). Only documents the keyword classifier is
# unsure about are sent, in one batch, through the guarded LLM (redacted, delimited as untrusted data).
# ---------------------------------------------------------------------------
from pydantic import BaseModel, Field  # noqa: E402

from readiness.models import ExtractedDocument  # noqa: E402
from readiness.ports import LLMProvider  # noqa: E402

CLASSIFIER_SYSTEM = (
    "You classify business documents for an infrastructure assessment. For each document pick exactly one class "
    "from: architecture, network, security_policy, compliance_audit, inventory, data_storage, identity, backup_dr, "
    "contract_license, ai_ml, operations, questionnaire, irrelevant. Use questionnaire only for a filled-in "
    "answer sheet to assessment questions. Use irrelevant for meeting notes, marketing, invoices and "
    "anything without technical or governance content. Return one item per document id."
)


class ClassifiedDoc(BaseModel):
    doc_id: str
    classification: DocClass
    confidence: float = Field(ge=0, le=1)


class ClassificationBatch(BaseModel):
    items: list[ClassifiedDoc]


def llm_refine_classification(
    docs: list[ExtractedDocument], llm: LLMProvider, min_keyword_confidence: float = 0.6, sample_chars: int = 1500
) -> list[ExtractedDocument]:
    """Re-classify low-confidence documents with the LLM; keep keyword results when the LLM is less sure."""
    unsure = [d for d in docs if d.text.strip() and d.classification_confidence < min_keyword_confidence]
    if not unsure:
        return docs
    prompt = "\n\n".join(
        f'<document id="{d.ref.id}" name="{d.ref.name.replace(chr(34), "")}">\n{d.text[:sample_chars]}\n</document>'
        for d in unsure
    )
    batch = llm.generate_structured(CLASSIFIER_SYSTEM, prompt, ClassificationBatch)
    verdicts = {v.doc_id: v for v in batch.items}
    for d in unsure:
        v = verdicts.get(d.ref.id)
        if v and v.confidence > d.classification_confidence:
            d.classification = v.classification
            d.classes = [v.classification]
            d.classification_confidence = v.confidence
    return docs
