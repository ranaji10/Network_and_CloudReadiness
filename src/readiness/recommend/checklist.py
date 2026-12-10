"""Requested-document checklist (REC-08): which of the documents we ask a client for are in the pack.

`config/requested_documents.yaml` is the list. A profile expects a document when it scores one of the document's
domains. Matching is deliberately simple and explainable:

* **found**: a file whose name (separators turned into spaces) matches one of the document's `match` patterns;
* **likely**: no file name matched, but the opening of a document of one of the expected classes does (a file
  called `scan_0042.pdf` whose first page is headed "Backup Policy");
* **missing**: neither.

Pure functions, no I/O beyond `load_requested_documents`. Matching runs on the file names and text as ingested,
before redaction or share-safe relabelling; the result carries document ids only, and the report resolves them
to whatever name the run is allowed to show (the real name, a pseudonym or an opaque label)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, field_validator

from readiness.models import DocClass, ExtractedDocument, RequestedDocumentItem, RequestedDocuments
from readiness.scoring.profiles import Profile

HEAD_CHARS = 400  # the title and first heading: how much of a document's opening the "likely" match reads
_SEPARATORS = re.compile(r"[_\-./\\]+")
_ID_RE = re.compile(r"^RD-[A-Z]{2,4}-\d{2}$")


class RequestedDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt field is an error, not silently ignored
    id: str
    title: str
    area: str
    classes: list[DocClass]
    domains: list[str]
    contains: str
    match: list[str]

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID_RE.match(v):
            raise ValueError(f"requested document id '{v}' must look like RD-NET-01")
        return v

    @field_validator("match")
    @classmethod
    def _patterns(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("a requested document needs at least one match pattern")
        for p in v:
            re.compile(p)
        return v

    def patterns(self) -> list[re.Pattern[str]]:
        return [re.compile(p, re.I) for p in self.match]


def load_requested_documents(config_dir: Path) -> list[RequestedDocument]:
    """The checklist from `config/requested_documents.yaml`; empty when a deployment ships without one."""
    path = Path(config_dir) / "requested_documents.yaml"
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text()) or {}
    docs = [RequestedDocument.model_validate(d) for d in data.get("documents", [])]
    ids = [d.id for d in docs]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"requested_documents.yaml repeats id(s) {duplicates}")
    return docs


def expected_for(profile: Profile, requested: list[RequestedDocument]) -> list[RequestedDocument]:
    """The documents a profile expects: those needed by at least one domain it scores."""
    scored = {d.id for d in profile.domains}
    return [r for r in requested if scored & set(r.domains)]


def title_of(name: str) -> str:
    """A file name as a title: folder and extension dropped, separators turned into spaces."""
    stem = name.replace("\\", "/").rsplit("/", 1)[-1]
    stem = stem.rsplit(".", 1)[0] if "." in stem else stem
    return _SEPARATORS.sub(" ", stem).strip()


def match_requested(
    docs: list[ExtractedDocument], profile: Profile, requested: list[RequestedDocument]
) -> list[tuple[RequestedDocument, Literal["found", "likely", "missing"], list[str]]]:
    """(requested document, status, ids of the pack documents that matched) for every document the profile
    expects, in checklist order. Stored questionnaire answers are not pack documents and never match."""
    pack = [d for d in docs if d.ref.source != "answers"]
    titles = {d.ref.id: title_of(d.ref.name) for d in pack}
    out: list[tuple[RequestedDocument, Literal["found", "likely", "missing"], list[str]]] = []
    for item in expected_for(profile, requested):
        patterns = item.patterns()
        by_title = [d.ref.id for d in pack if any(p.search(titles[d.ref.id]) for p in patterns)]
        if by_title:
            out.append((item, "found", by_title))
            continue
        classes = set(item.classes)
        by_head = [
            d.ref.id
            for d in pack
            if classes & set(d.classes or [d.classification]) and any(p.search(d.text[:HEAD_CHARS]) for p in patterns)
        ]
        out.append((item, "likely" if by_head else "missing", by_head))
    return out


def build_checklist(
    matches: list[tuple[RequestedDocument, Literal["found", "likely", "missing"], list[str]]],
    names: dict[str, str],
) -> RequestedDocuments:
    """The report model. `names` maps document id to the name this run may show."""
    items = [
        RequestedDocumentItem(
            id=item.id,
            title=item.title,
            area=item.area,
            status=status,
            documents=[names[i] for i in ids if i in names],
            contains=item.contains,
        )
        for item, status, ids in matches
    ]
    return RequestedDocuments(
        items=items,
        expected=len(items),
        found=sum(1 for i in items if i.status == "found"),
        likely=sum(1 for i in items if i.status == "likely"),
        missing=sum(1 for i in items if i.status == "missing"),
    )


def render_request_list(profile: Profile, requested: list[RequestedDocument]) -> str:
    """Markdown list to send a client before they submit anything: what to provide and what it should hold."""
    expected = expected_for(profile, requested)
    lines = [
        f"# Documents requested for the assessment (profile: {profile.name})\n",
        f"{len(expected)} documents. Send what exists as it is; do not write anything new for this. If a document "
        "does not exist, say so: that is an answer too. Spreadsheets as CSV or XLSX and text documents with "
        "selectable text are read best.\n",
    ]
    area = ""
    for item in expected:
        if item.area != area:
            area = item.area
            lines.append(f"\n## {area}\n")
        lines.append(f"- [ ] **{item.title}**: {item.contains}")
    return "\n".join(lines) + "\n"
