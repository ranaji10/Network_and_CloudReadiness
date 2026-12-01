"""Migration wave planning from inventory documents (REC-05, the V1 "roadmap generator" waves; REC-07).

Pure functions, no I/O beyond `load_wave_config`. The planner reads the *redacted* text of every document the
classifier put in the `inventory` class (as its primary or a secondary class) and looks for **tables of
systems**: a header row with a column named like a host or server (`system_columns`), followed by data rows.
Each data row is one system, labelled by the cell in that column, and is placed in the first wave, tested from
the highest `order` down, whose signals match the row. Rows that match nothing go to `default_wave`.

What is deliberately not read (REC-07): prose, tables without a system column (licence lists, summaries,
document-control blocks) and anything outside a table. The first planner took every line of an inventory
document as a row and counted 1,930 "systems" in a 202-server estate. When no table has a host column, tables
with an application column (`application_columns`) are used instead, so an application portfolio still yields
a plan; the two kinds are never mixed, and a system listed in several documents is counted once.

The `reason` recorded for a row is the configured signal, never document text. The `system` label is the cell
from the redacted row, capped at `MAX_LABEL_CHARS`; with `opaque_labels` (share-safe reports) it is replaced by
`system-NNN`, so a report that leaves the tenant carries no cell text at all. Output ordering is deterministic:
documents in pipeline order, rows in document order, waves by `order`."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from readiness.models import DocClass, ExtractedDocument, MigrationWave, MigrationWavePlan, WaveSystem
from readiness.scoring.engine import compile_signal

MAX_LABEL_CHARS = 60
MIN_TABLE_CELLS = 2  # a header or data row needs at least this many cells
NO_MATCH_REASON = "no signal matched (default wave)"
_PIPE_SPLIT = re.compile(r"[|\t]")
_CSV_SPLIT = re.compile(r"[,;]")
_SEPARATOR_LINE = re.compile(r"^[\s|:\-=+]+$")  # markdown table rules such as |---|:--:|
_SHEET_MARKER = "## sheet:"  # emitted by ingestion.extract._xlsx


class WaveDef(BaseModel):
    id: str
    name: str
    order: int
    description: str = ""
    signals: list[str] = Field(min_length=1)

    @field_validator("signals")
    @classmethod
    def _compile(cls, signals: list[str]) -> list[str]:
        for s in signals:
            try:
                compile_signal(s)
            except re.error as exc:
                raise ValueError(f"invalid wave signal {s!r}: {exc}") from exc
        return signals


class WaveConfig(BaseModel):
    version: str = "1"
    default_wave: str
    max_rows_per_wave: int = Field(default=25, ge=1)
    # Header cells (lower-case) that name the system of a row. A table is read only when its header has one.
    system_columns: list[str] = []
    # Used only when no table in the pack has a system column: an application portfolio.
    application_columns: list[str] = []
    # A header must also carry one of these cells (sizing, OS, placement) to count as a table of systems;
    # "device" or "instance" alone also heads licence metrics and price lists. Empty = no such requirement.
    table_hints: list[str] = []
    waves: list[WaveDef] = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def _legacy_header_cells(cls, data: object) -> object:
        # `header_cells` was the single list before REC-07; accept it as `system_columns`.
        if isinstance(data, dict) and "header_cells" in data:
            data = dict(data)
            data.setdefault("system_columns", data.pop("header_cells"))
        return data

    @model_validator(mode="after")
    def _consistent(self) -> WaveConfig:
        ids = [w.id for w in self.waves]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate wave ids: {dupes}")
        if self.default_wave not in ids:
            raise ValueError(f"default_wave {self.default_wave!r} is not one of {ids}")
        return self


def load_wave_config(config_dir: Path) -> WaveConfig:
    path = config_dir / "recommendations" / "waves.yaml"
    return WaveConfig.model_validate(yaml.safe_load(path.read_text()))


def _normalise_cell(cell: str) -> str:
    return " ".join(cell.strip().strip("\"'`*").split()).lower()


def _cells(line: str, splitter: re.Pattern[str]) -> list[str]:
    cells = [c.strip() for c in splitter.split(line)]
    while cells and not cells[0]:  # a markdown row starts and ends with a pipe
        cells.pop(0)
    while cells and not cells[-1]:
        cells.pop()
    return cells


def _header(line: str, columns: set[str], hints: set[str]) -> tuple[re.Pattern[str], int] | None:
    """(cell splitter, index of the system column) when `line` is a table header naming one (and, when `hints`
    is given, at least one hint column), else None. Pipes and tabs are tried first (XLSX rows, Markdown and
    DOCX tables), then commas and semicolons (CSV)."""
    for splitter in (_PIPE_SPLIT, _CSV_SPLIT):
        cells = [_normalise_cell(c) for c in _cells(line, splitter)]
        if len(cells) < MIN_TABLE_CELLS:
            continue
        if hints and not any(c in hints or any(c.startswith(h + " ") for h in hints) for c in cells):
            continue
        for index, cell in enumerate(cells):
            if cell in columns:
                return splitter, index
    return None


def split_rows(text: str, columns: list[str], hints: list[str] | None = None) -> list[tuple[str, str]]:
    """`(system_label, row_text)` for every data row of every table in `text` whose header has a cell in
    `columns` (and one in `hints`, when given). A table ends at a blank line, an XLSX sheet marker, a line with
    too few cells to reach the system column, or the next header. Exposed for tests."""
    wanted = {_normalise_cell(c) for c in columns}
    hinted = {_normalise_cell(h) for h in hints or []}
    rows: list[tuple[str, str]] = []
    table: tuple[re.Pattern[str], int] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.lower().startswith(_SHEET_MARKER):
            table = None
            continue
        if _SEPARATOR_LINE.match(line):
            continue
        header = _header(line, wanted, hinted)
        if header is not None:
            table = header
            continue
        if table is None:
            continue
        splitter, index = table
        cells = _cells(line, splitter)
        if len(cells) <= index or len(cells) < MIN_TABLE_CELLS:
            table = None  # prose after the table
            continue
        label = cells[index].strip("\"'`*")
        if not any(ch.isalnum() for ch in label):
            continue
        rows.append((label[:MAX_LABEL_CHARS], line))
    return rows


def plan_waves(docs: list[ExtractedDocument], config: WaveConfig, opaque_labels: bool = False) -> MigrationWavePlan:
    """Build the wave plan from the inventory documents in `docs` (already redacted). Always returns a plan;
    `inventory_documents` lists the documents a system table was read from and is empty when there is none.
    `opaque_labels` replaces every system label by `system-NNN` (share-safe reports, GRD-09)."""
    inventory = [d for d in docs if DocClass.INVENTORY in d.all_classes and d.text.strip()]
    per_doc: list[tuple[ExtractedDocument, list[tuple[str, str]]]] = []
    for columns in (config.system_columns, config.application_columns):
        per_doc = [(d, split_rows(d.text, columns, config.table_hints)) for d in inventory] if columns else []
        if any(rows for _, rows in per_doc):
            break
    # highest order first: a legacy signal beats a core signal beats a quick win
    by_precedence = sorted(config.waves, key=lambda w: (-w.order, w.id))
    compiled = {w.id: [(s, compile_signal(s)) for s in w.signals] for w in config.waves}
    placed: dict[str, list[WaveSystem]] = {w.id: [] for w in config.waves}
    seen: set[str] = set()  # one system, however many documents and sheets list it
    used: list[str] = []
    for d, rows in per_doc:
        for label, row in rows:
            key = label.lower()
            if key in seen:
                continue
            seen.add(key)
            if d.ref.name not in used:
                used.append(d.ref.name)
            wave_id, reason = config.default_wave, NO_MATCH_REASON
            for w in by_precedence:
                hit = next((s for s, rx in compiled[w.id] if rx.search(row)), None)
                if hit is not None:
                    wave_id, reason = w.id, hit
                    break
            shown = f"system-{len(seen):03d}" if opaque_labels else label
            placed[wave_id].append(WaveSystem(system=shown, reason=reason, source_doc=d.ref.name))
    waves = [
        MigrationWave(
            id=w.id,
            name=w.name,
            order=w.order,
            description=w.description,
            count=len(placed[w.id]),
            systems=placed[w.id][: config.max_rows_per_wave],
        )
        for w in sorted(config.waves, key=lambda w: (w.order, w.id))
    ]
    return MigrationWavePlan(
        waves=waves,
        inventory_documents=used,
        total_systems=sum(w.count for w in waves),
        default_wave=config.default_wave,
        max_rows_per_wave=config.max_rows_per_wave,
    )
