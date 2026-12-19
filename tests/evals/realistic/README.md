# SYNTHETIC realistic pack and answer key (SCR-10)

The 20 packs under `../packs/` are small and written to exercise one behaviour each. This folder holds the
opposite: one pack that looks like what a client actually sends, and an **answer key** saying what a human
assessor concludes from it. It is how we know whether a scoring change made the tool better or just different.

## What is here

| Path | In git | What |
|---|---|---|
| `aamar_mach/answer_key.yaml` | yes | Verdict, confidence, rationale and stated weaknesses for each of the 59 checks |
| `aamar_mach/engagement_terms.yaml` | yes | The engagement term list for the pack (GRD-13): the worked example of `docs/runbooks/REDACTION_REVIEW.md` |
| `aamar_mach/docs/` | **no** (git-ignored) | The 46 documents of the pack: PDF, DOCX, XLSX, PPTX, CSV, Markdown, about 7 MB |

Everything here is SYNTHETIC. "Aamar Mach" is a fictional seafood retailer invented for this purpose; nothing
in the pack or in the answer key comes from a client or from any real assessment.
The documents are kept out of the repository for size and because the repository is public. Ask the product
owner for the pack folder.

## How the key was written

Three reviewers, one per scoring domain, read the extracted text of the documents and the check questions.
They did not see the tool's signals, its configuration or any report, so the key does not inherit the engine's
blind spots. Each verdict carries citations that were verified as verbatim quotes. The rubric is at the top of
the key. Verdicts marked `confidence: low` or `medium` are ones where a reasonable assessor could differ by
one step; expect a ceiling around 90% exact agreement even for a perfect reader.

## Running it

```
make eval-realistic PACK=/path/to/aamar_mach_docs            # rules only
make eval-realistic PACK=/path/to/aamar_mach_docs JUDGE=1    # with the configured LLM judge (mock by default)
READINESS_REALISTIC_PACK_DIR=/path/to/aamar_mach_docs make test   # also runs tests/evals/test_realistic.py
```

`scripts/eval_answer_key.py` prints agreement with the key, over-claims (the report is more favourable than the
key: the costly error), under-claims, and the share of documented weaknesses the report surfaces. With
`--judge` it adds calls, tokens, cost and seconds, and `--json runs.jsonl` appends one line per run, which is
how two model providers are compared on the same pack (LLM-07, `docs/runbooks/COMPARE_JUDGES.md`).

## Where the rule engine stands

| Engine | Exact | Over-claims | Under-claims | Posture score |
|---|---:|---:|---:|---:|
| Before SCR-11 (keyword presence anywhere) | 18 / 59 (31%) | 39 | 2 | 96 |
| After SCR-11, ING-10 (home documents, stated gaps, artefact checks) | 46 / 59 (78%) | 7 | 6 | 66 |

The floors in `test_realistic.py` sit just under the second row. A rule engine reads words, not meaning: the
remaining disagreements are judgement calls (is an overdue review material?) that the LLM judge exists for.
One pack is one data point; SCR-04 repeats this on real, anonymised packs.
