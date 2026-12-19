"""Markdown renderer. The report is the client-facing deliverable; keep it readable and honest about
coverage. Snippets are included only if the run was configured to include them."""

from __future__ import annotations

from readiness.models import AssessmentReport, CheckStatus

# REC-04: printed once under the actions heading, in Markdown and PDF. Bands are indicative, not a quote.
COST_BAND_LEGEND = (
    "cost bands: indicative monthly run cost for a mid-sized organisation (none = no recurring cost, "
    "low < ~500 USD, medium ~500-5,000, high > ~5,000); varies by region and usage, not a quote; "
    "see config/recommendations/catalog.yaml"
)

# Printed under "How the score is calculated" in the Markdown and PDF reports (one text, so they cannot drift).
SCORING_METHOD = (
    "Each area is made of weighted pillars; each pillar is a set of checks with points. Evidence counts only "
    "when it comes from a document that describes the control (a network design for a firewall check); the same "
    "words elsewhere, such as a product name in a licence sheet, are a mention and leave the check at "
    "NO EVIDENCE. A check is PASS when two or more independent signals (or one strong signal, or a document "
    "dedicated to the control) are found, and PARTIAL on a single weak signal, or when the control is described "
    "but the documents themselves state a weakness next to it (listed in section 3a) or an explicit exception. "
    "It is FAIL when the documents state the control is absent and nothing shows it in place. Checks that ask "
    "whether a register or inventory exists are not lowered by the weaknesses that register lists. Posture = "
    "earned points / available points, weighted. Coverage = share of checks with any evidence, weighted. Checks "
    "map to CSA Cloud Controls Matrix v4.1 controls where applicable. A rule engine reads words, not meaning: "
    "treat every verdict as a first draft for the analyst (or the model judge, when enabled) to confirm."
)

_ICON = {
    CheckStatus.MET: "PASS",
    CheckStatus.PARTIAL: "PARTIAL",
    CheckStatus.NOT_MET: "FAIL",
    CheckStatus.UNKNOWN: "NO EVIDENCE",
}


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _render_waves(report: AssessmentReport, lines: list[str], section: int) -> int:
    """Appends the migration-wave section. Returns the number of numbered sections it added (0 or 1): when the
    profile asked for waves but no inventory document was found, only a one-line note is written."""
    plan = report.migration_waves
    assert plan is not None
    if not plan.inventory_documents:
        lines.append(
            "\n_Migration waves: no table of systems was found in an `inventory` document, so no wave plan was "
            "produced. Supply a server, VM or application inventory as a table (CSV, XLSX or a document table) "
            "with a host or application column to get one._"
        )
        return 0
    lines.append(f"\n## {section}. Migration waves\n")
    lines.append(
        f"{plan.total_systems} system(s) read from {len(plan.inventory_documents)} inventory document(s): "
        + ", ".join(f"`{n}`" for n in plan.inventory_documents)
        + ". **How to read this:** only tables with a host (or, failing that, an application) column are read; "
        "each row is one system, counted once however many documents list it, and is placed in the first wave, "
        "from legacy down to quick wins, whose configured signal matches the row; the signal is the *reason*. Rows "
        f"matching nothing go to the `{plan.default_wave}` wave. System labels come from the redacted documents "
        "(fully qualified host names appear as pseudonyms; a share-safe report shows `system-NNN` only). At most "
        f"{plan.max_rows_per_wave} rows are listed per wave; the count is always complete. Treat the plan as a "
        "starting point for dependency mapping, not as a schedule."
    )
    for w in plan.waves:
        lines.append(f"\n### {w.name} ({w.count})\n")
        if w.description:
            lines.append(f"{w.description}\n")
        if not w.systems:
            lines.append("_No inventory row matched this wave._")
            continue
        lines.append("| System | Reason | Source document |")
        lines.append("|---|---|---|")
        for s in w.systems:
            # code span: a pseudonym such as <host-01> must not be read as an HTML tag by Markdown renderers
            lines.append(f"| `{_cell(s.system)}` | {_cell(s.reason)} | {_cell(s.source_doc)} |")
        if w.count > len(w.systems):
            hidden = w.count - len(w.systems)
            lines.append(f"\n_… and {hidden} more row(s) not listed (cap of {plan.max_rows_per_wave})._")
    return 1


def stated_weaknesses(report: AssessmentReport) -> list[tuple[str, str, str, str, str]]:
    """(check id, check title, document, how it is stated, snippet) for every weakness the documents state next
    to a control (SCR-11). "How it is stated" is the configured phrase or negative signal, never document text;
    the snippet is empty unless the run included evidence snippets."""
    rows: list[tuple[str, str, str, str, str]] = []
    for d in report.domains:
        for p in d.pillars:
            for c in p.checks:
                for e in c.evidence:
                    if e.kind == "gap":
                        rows.append((c.check_id, c.title, e.doc_name, f"{e.gap} (near: {e.signal})", e.snippet))
                    elif e.kind == "negative":
                        rows.append((c.check_id, c.title, e.doc_name, e.signal.removeprefix("NEGATIVE:"), e.snippet))
    return rows


def stated_weakness_lines(report: AssessmentReport) -> list[str]:
    rows = stated_weaknesses(report)
    lines = ["### 3a. Weaknesses the documents state\n"]
    if not rows:
        lines.append("_None found next to the controls assessed._\n")
        return lines
    lines.append(
        "Places where a document that describes a control also says something is late, missing, excepted or "
        "not working. Each one holds its check at PARTIAL (register and inventory checks excepted) until an "
        "analyst has read it: some are material, some are housekeeping. Up to six are listed per check; the "
        "phrase shown is the configured wording that matched (config/gap_language.yaml).\n"
    )
    lines.append("| Check | Document | Stated as | Text |")
    lines.append("|---|---|---|---|")
    for check_id, title, doc, how, snippet in rows:
        text = f"> {_cell(snippet[:200])}" if snippet else "_(run with snippets to see the text)_"
        lines.append(f"| {check_id} {_cell(title)} | {_cell(doc)} | {_cell(how)} | {text} |")
    lines.append("")
    return lines


REQUESTED_STATUS = {"found": "FOUND", "likely": "LIKELY", "missing": "NOT FOUND"}
# One text for Markdown and PDF, so they cannot drift.
REQUESTED_NOTE = (
    "FOUND: a file whose name matches. LIKELY: no file name matched, but a document of the right kind opens "
    "with a matching heading. NOT FOUND: neither; a topic covered inside a broader document shows as not found "
    "here even though the checks may still have read its content. If a document does not exist, say so: that "
    "is an answer too."
)


def requested_document_lines(report: AssessmentReport) -> list[str]:
    """Section 2a: which of the requested documents the pack holds (REC-08). Empty without a checklist."""
    rd = report.requested_documents
    if rd is None or not rd.items:
        return []
    lines = ["\n### 2a. Requested documents\n"]
    lines.append(
        f"The `{report.profile}` profile expects {rd.expected} kinds of document: **{rd.found} found**, "
        f"{rd.likely} likely, **{rd.missing} not found**. {REQUESTED_NOTE}\n"
    )
    missing = [i for i in rd.items if i.status == "missing"]
    if missing:
        lines.append("**Not found: please provide, or confirm they do not exist**\n")
        lines.append("| Requested document | Area | What it should contain |")
        lines.append("|---|---|---|")
        for i in missing:
            lines.append(f"| {_cell(i.title)} | {_cell(i.area)} | {_cell(i.contains)} |")
        lines.append("")
    present = [i for i in rd.items if i.status != "missing"]
    if present:
        lines.append("| Requested document | Status | Matched by |")
        lines.append("|---|---|---|")
        for i in present:
            names = ", ".join(i.documents[:3]) + (", …" if len(i.documents) > 3 else "")
            lines.append(f"| {_cell(i.title)} | {REQUESTED_STATUS[i.status]} | {_cell(names)} |")
    return lines


def render(report: AssessmentReport) -> str:
    lines: list[str] = []
    lines.append("# Network, Cloud & Agentic-AI Readiness Assessment\n")
    # A share-safe report leaves the tenant; its id is an operator label that can name the client.
    tenant = "withheld" if report.redaction.share_safe else report.tenant_id
    lines.append(
        f"*Report {report.id} · tenant `{tenant}` · {report.created_at:%Y-%m-%d %H:%M UTC} · "
        f"profile `{report.profile}` v{report.profile_version} · tool v{report.tool_version}*\n"
    )
    lines.append("## 1. Scores at a glance\n")
    lines.append("| Area | Posture score | Grade | Evidence coverage |")
    lines.append("|---|---:|:-:|---:|")
    lines.append(f"| **Overall** | **{report.overall_score:.0f} / 100** | | **{report.overall_coverage:.0f}%** |")
    for d in report.domains:
        lines.append(f"| {d.name} | {d.score:.0f} / 100 | {d.grade} | {d.coverage:.0f}% |")
    hc = report.domains[0].thresholds.get("high_confidence_coverage", 70) if report.domains else 70
    lines.append("")
    if report.overall_coverage < hc:
        lines.append(
            f"> **Evidence coverage is below the {hc:.0f}% confidence threshold.** The posture score is only as good "
            "as the documents supplied. Work through the *discovery* items in section 4 before acting on the actions."
        )
    else:
        lines.append(
            f"> Evidence coverage meets the {hc:.0f}% confidence threshold; "
            "the posture scores can be used for planning."
        )
    lines.append("\n### How the score is calculated\n")
    lines.append(SCORING_METHOD)
    lines.append("\n## 2. Documents reviewed\n")
    lines.append("| Document | Class | Source |")
    lines.append("|---|---|---|")
    for ref in report.documents:
        lines.append(f"| {ref.name} | {report.document_classes.get(ref.id, '-')} | {ref.source} |")
    if "answers_included" in report.extra:
        n_ans, n_docs = report.extra["answers_included"], report.extra.get("answer_documents", 0)
        lines.append(
            f"\n{n_ans} questionnaire answer(s) from {n_docs} answer document(s) stored in the tenant workspace "
            "were included as evidence (source `answers`). Only the answer text is scored, not the questions."
        )
    lines.extend(requested_document_lines(report))
    lines.append("\n## 3. Detailed findings\n")
    for d in report.domains:
        lines.append(f"### {d.name} — {d.score:.0f}/100 (grade {d.grade}, coverage {d.coverage:.0f}%)\n")
        for p in d.pillars:
            lines.append(
                f"#### {p.name} (weight {p.weight:g}) — {p.points:g}/{p.max_points:g} pts, "
                f"coverage {p.coverage * 100:.0f}%\n"
            )
            lines.append("| Check | Result | Pts | CCM | Rationale |")
            lines.append("|---|---|---:|---|---|")
            for c in p.checks:
                ev = ""
                if c.evidence:
                    names = sorted({e.doc_name for e in c.evidence})
                    ev = " _(" + ", ".join(names[:3]) + (", …" if len(names) > 3 else "") + ")_"
                    seen: set[str] = set()
                    snippets = []
                    for e in c.evidence:  # one snippet per document keeps the table readable
                        if e.snippet and e.doc_name not in seen:
                            seen.add(e.doc_name)
                            snippets.append(e.snippet)
                    snippets = snippets[:2]
                    if snippets:
                        ev += "<br>" + "<br>".join(f"> {s[:160]}" for s in snippets)
                lines.append(
                    f"| {c.check_id} {c.title} | {_ICON[c.status]} | {c.points:g}/{c.max_points:g} | "
                    f"{', '.join(c.ccm_controls)} | {c.rationale}{ev} |"
                )
            lines.append("")
    lines.extend(stated_weakness_lines(report))
    lines.append("## 4. Recommendations\n")
    actions = [r for r in report.recommendations if r.kind == "action"]
    disc = [r for r in report.recommendations if r.kind == "discovery"]
    lines.append(f"### 4a. Actions ({len(actions)}) — prioritised\n")
    lines.append(f"_{COST_BAND_LEGEND}_\n")
    for i, r in enumerate(actions, 1):
        lines.append(f"**{i}. {r.title}** · effort {r.effort} · impact {r.impact} · check {r.check_id}")
        if r.rationale:
            lines.append(f"  \n{r.rationale}")
        closes = r.closes_check_ids or [r.check_id]
        titles = r.closes_titles if len(r.closes_titles) == len(closes) else [""] * len(closes)
        lines.append("  \nCloses: " + ", ".join(f"{cid} {t}".strip() for cid, t in zip(closes, titles, strict=True)))
        for o in r.options:
            # REC-03: the product links to its official documentation when the catalog has a url
            product = f"[{o.product}]({o.url})" if o.url else o.product
            # REC-04: the indicative monthly cost band follows the product, before the note
            band = f" · cost: {o.cost_band}" if o.cost_band else ""
            lines.append(f"- **{o.provider.upper()}**: {product}{band}" + (f" — {o.note}" if o.note else ""))
        lines.append("")
    lines.append(f"### 4b. Discovery — evidence to collect ({len(disc)})\n")
    if disc:
        lines.append(
            f'Answer these with `readiness answer {report.id} --check <check id> --answer "..."` '
            f"(or `POST /assessments/{report.id}/answers`), then re-run with answers included "
            "(`readiness assess <source> --include-answers` or `POST /assessments/"
            f"{report.id}/rerun`): the answers count as evidence on the next run.\n"
        )
    for r in disc:
        lines.append(f"- **{r.check_id}** {r.title.removeprefix('Provide evidence for: ')}")
        for q in r.caiq_questions[:3]:
            lines.append(f"  - {q}")
    section = 5
    if report.migration_waves is not None:
        section += _render_waves(report, lines, section)
    lines.append(f"\n## {section}. Data handling\n")
    lines.append(
        f"Redaction mode `{report.redaction.mode}`; LLM provider `{report.llm_provider}`. Redaction counts: "
        + (", ".join(f"{k}={v}" for k, v in report.redaction.counts.items()) or "none")
        + ". No document content is stored in logs; see docs/security/DATA_HANDLING_POLICY.md."
    )
    if report.redaction.engagement_terms:
        lines.append(
            f"\n{report.redaction.engagement_terms} engagement term(s) supplied by the operator were replaced in "
            "document text, document names and prompts (counts above as `term:<category>`)."
        )
    if report.redaction.share_safe:
        lines.append(
            "\n**Rendered share-safe.** Identifiers are masked (not pseudonymised), evidence snippets are omitted "
            "and documents are referred to by opaque labels (`doc-xxxxxx`, derived from the file hash) instead of "
            "their names. The label-to-name map exists only in the run's audit log inside the tenant workspace."
        )
    usage = report.extra.get("llm_usage")
    if usage:
        cost = usage.get("estimated_cost_usd")
        cost_txt = (
            f"about USD {cost:.4f} at list price" if cost is not None else "cost not estimated (no pricing entry)"
        )
        lines.append(
            f"\nModel usage: {usage.get('calls', 0)} call(s) to `{usage.get('model') or usage.get('provider')}`, "
            f"{usage.get('input_tokens', 0):,} input and {usage.get('output_tokens', 0):,} output tokens, {cost_txt}."
        )
    if report.warnings:
        lines.append("\n## Warnings\n")
        lines.extend(f"- {w}" for w in report.warnings)
    return "\n".join(lines) + "\n"
