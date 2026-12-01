"""Measure an assessment of a document pack against its answer key (SCR-10, LLM-07).

    uv run python scripts/eval_answer_key.py --pack <folder> [--key <answer_key.yaml>] [--judge] [--json out.json]

Rules only by default. With `--judge` the LLM judge refines the verdicts using whatever provider the environment
selects (`READINESS_LLM_PROVIDER`, `READINESS_LLM_MODEL`, `READINESS_ALLOW_LLM_EGRESS`): the mock by default, a
real model only when the operator has enabled egress. Run it once per provider to compare them; every run prints
the same numbers (agreement with the key, over- and under-claims, weaknesses surfaced, tokens, cost, seconds)
and `--json` appends one line per run to a file, so the runs line up in a table.

The pack is never copied: it is read where it is, the report goes to a temporary workspace (or `--out`), and
nothing but numbers and check ids is printed. Exit 1 when `--min-exact` or `--max-over` is not met."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_KEY = ROOT / "tests" / "evals" / "realistic" / "aamar_mach" / "answer_key.yaml"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--pack", required=True, help="folder (or gs://, s3://, gdrive:// source) holding the pack")
    ap.add_argument("--key", type=Path, default=DEFAULT_KEY)
    ap.add_argument("--profile", default=None, help="scoring profile (default: the key's)")
    ap.add_argument("--judge", action="store_true", help="refine verdicts with the configured LLM judge")
    ap.add_argument("--out", type=Path, default=None, help="workspace for the report (default: a temp folder)")
    ap.add_argument("--json", type=Path, default=None, help="append the summary as one JSON line to this file")
    ap.add_argument("--label", default="", help="name of this run in the JSON line (default: provider/model)")
    ap.add_argument("--min-exact", type=float, default=0.0, help="fail below this share of exact verdicts (0-1)")
    ap.add_argument("--max-over", type=int, default=-1, help="fail above this number of over-claims")
    ap.add_argument("-v", "--verbose", action="store_true", help="list every disagreement")
    args = ap.parse_args(argv)

    from readiness.config import get_settings
    from readiness.pipeline import run_assessment
    from readiness.scoring.answer_key import compare, load_answer_key, summary

    key = load_answer_key(args.key)
    workspace = args.out or Path(tempfile.mkdtemp(prefix="readiness-eval-"))
    settings = get_settings().model_copy(update={"workspace_dir": workspace, "use_llm_judge": args.judge})
    started = time.monotonic()
    report, _ = run_assessment(args.pack, settings, args.profile or key.profile)
    seconds = round(time.monotonic() - started, 1)
    agreement = compare(report, key)
    usage = report.extra.get("llm_usage") or {}
    provider = report.llm_provider if args.judge else "rules"
    model = usage.get("model") or ""
    row = summary(
        agreement,
        {
            "label": args.label or (f"{provider}/{model}" if model else provider),
            "provider": provider,
            "model": model,
            "overall_score": report.overall_score,
            "overall_coverage": report.overall_coverage,
            "seconds": seconds,
            "llm_calls": usage.get("calls", 0),
            "input_tokens": usage.get("input_tokens", 0),
            "output_tokens": usage.get("output_tokens", 0),
            "estimated_cost_usd": usage.get("estimated_cost_usd"),
            "tool_version": report.tool_version,
        },
    )
    print(f"\npack {key.pack}: {row['label']}  (score {report.overall_score}, coverage {report.overall_coverage}%)")
    print(
        f"  exact {agreement.exact}/{agreement.checks} ({row['exact_pct']}%)   over-claims {agreement.over_claims}   "
        f"under-claims {agreement.under_claims}   weaknesses surfaced {agreement.weaknesses_surfaced}/"
        f"{agreement.weaknesses_expected} ({row['weaknesses_surfaced_pct']}%)"
    )
    print(f"  key->report: {agreement.confusion}")
    for dom, n in agreement.by_domain.items():
        print(f"  {dom}: exact {n['exact']}/{n['checks']}, over {n['over_claims']}, under {n['under_claims']}")
    if args.judge:
        print(
            f"  judge: {agreement.judged_by_llm} verdict(s) from the model, {row['llm_calls']} call(s), "
            f"{row['input_tokens']} in / {row['output_tokens']} out tokens, cost {row['estimated_cost_usd']}, "
            f"{seconds}s"
        )
    if args.verbose:
        for d in agreement.disagreements:
            print(
                f"    {d.direction:5} {d.check_id} key={d.key.value} report={d.report.value} ({d.judged_by}) {d.title}"
            )
    if args.json:
        with args.json.open("a") as fh:
            fh.write(json.dumps(row) + "\n")
    failed = agreement.exact_ratio < args.min_exact or (0 <= args.max_over < agreement.over_claims)
    if failed:
        print(f"  FAILED: needs exact >= {args.min_exact:.0%} and over-claims <= {args.max_over}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
