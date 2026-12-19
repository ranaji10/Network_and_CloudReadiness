# Comparing model providers as the judge (LLM-07)

The rule engine reads words. The judge reads meaning: it is what decides whether "firewall rule review seven
months overdue" makes a check PARTIAL. Which model does that best is an empirical question, and this runbook
answers it on a pack with a human answer key (`tests/evals/realistic/README.md`).

**Only on a fictional or signed-off pack.** A real model receives the redacted text of the documents. The
redaction rules do not remove names of people, organisations, sites or unqualified host names (the rehearsal on
the fictional pack left the company name in 642 places), so no client pack goes through this until GRD-04 is
signed off. `READINESS_ALLOW_LLM_EGRESS` stays `false` everywhere except the shell you run this in.

For the fictional pack, run with its term list so the comparison is made on the text a model would really be
given: `export READINESS_ENGAGEMENT_TERMS_FILE=tests/evals/realistic/aamar_mach/engagement_terms.yaml`
(`docs/runbooks/REDACTION_REVIEW.md`).

## What is compared

Same pack, same answer key, same prompts, same documents selected per pillar (the selection is deterministic).
Only the provider and model change. Each run reports:

| Number | Meaning |
|---|---|
| exact | checks where the verdict equals the key's (a perfect reader tops out near 90%: some key verdicts are judgement calls) |
| over-claims | the verdict is more favourable than the key. The costly error |
| under-claims | less favourable than the key |
| weaknesses surfaced | of the checks the key holds below `met`, those reported below `met` or with a listed weakness |
| judged by model | verdicts the model changed with confidence above `llm_override_min_confidence` |
| calls, tokens, cost, seconds | from `GuardedLLM` usage accounting and `config/llm_pricing.yaml` |

## Run it

```bash
PACK=/path/to/the/pack/documents
export READINESS_ALLOW_LLM_EGRESS=true        # this shell only; never in .env, code or committed config

# baseline: rules only
uv run python scripts/eval_answer_key.py --pack "$PACK" --json runs.jsonl

# Gemini (API key in GEMINI_API_KEY, or Vertex AI through Application Default Credentials)
READINESS_LLM_PROVIDER=gemini READINESS_LLM_MODEL=gemini-3.5-flash \
  uv run --extra gcp python scripts/eval_answer_key.py --pack "$PACK" --judge --json runs.jsonl -v

# Claude (API key in ANTHROPIC_API_KEY)
READINESS_LLM_PROVIDER=anthropic READINESS_LLM_MODEL=claude-opus-5-5 \
  uv run --extra anthropic python scripts/eval_answer_key.py --pack "$PACK" --judge --json runs.jsonl -v
```

Run each model twice: `temperature` is 0 where the provider allows it, but verdicts can still move, and a
provider whose two runs disagree on many checks is telling you something. Add a cheaper and a stronger model
per provider (`READINESS_LLM_MODEL`) so the comparison is not one data point each. `runs.jsonl` holds one line
per run; `python -c "import json,sys; [print(json.loads(l)) for l in open('runs.jsonl')]"` or a spreadsheet
turns it into the table for the decision record.

Practical notes from the first runs (2026-12-11, `docs/decisions/ADR-20261211-judge-provider-gemini-measured.md`):

- Model ids that exist on Vertex AI today: `gemini-3.8-flash`, `gemini-3.5-flash`, `gemini-3.5-flash-lite`,
  `gemini-4-argon`. Check the model-versions page before a run; a retired id returns 404.
- From Cloud Shell, Vertex AI works with the shell's own credentials: set `GOOGLE_CLOUD_PROJECT`, leave
  `GEMINI_API_KEY` unset, and no key ever exists. Run with `nohup ... &`; a run takes 7 to 12 minutes.
- One request in six runs never returned. `READINESS_LLM_REQUEST_TIMEOUT_SECONDS` (default 300) now ends such
  a call with an error; run that model again.
- Different models can run side by side; the selection of documents is the same for each.

## Reading the result

1. **Over-claims first.** A judge that passes checks the key holds at PARTIAL is worse than the rules alone,
   whatever its exact score.
2. **Then exact agreement**, then how many weaknesses it surfaces.
3. **Then cost and time** per run of a 45-document pack, and the provider's data-use terms
   (`docs/security/LLM_PROVIDER_CHECKLIST.md`): where the text is processed, retention, training use.
4. Read the rationales of the disagreements (`report.md` in the run's workspace). A judge can disagree with the
   key and be right; when it is, fix the key and say so in the decision record.

Record the choice in `docs/decisions/ADR-<date>-default-judge-provider.md` with the table. The default in
code stays `mock`; the ADR names the provider an operator switches to once egress is approved.

## What the judge is shown

Per pillar, the eight best-ranked home documents (`READINESS_JUDGE_MAX_DOCS_PER_PILLAR`) share
`READINESS_JUDGE_BATCH_CHARS` (60,000). A document that fits its share is sent whole; a longer one is sent as
its opening plus the passages around every signal of the pillar's checks, sampled across the whole document
(`scoring/engine.evidence_excerpt`). The system prompt carries the assessor rubric the answer key was written
to and the check list, never document text. On the 45-document pack that is 15 calls and about 0.8 million
characters of redacted text per run.
