# Judge provider: Gemini measured against the answer key; default not chosen until Claude is measured

Status: proposed
Date: 2026-12-11

## Context
The rule engine reads words. On the realistic pack it agrees with the independent answer key on 46 of 59
checks and stops there: the remaining disagreements are judgement calls (is a seven-month-overdue review
material?) that need a reader of meaning. LLM-07 asks which model is that reader, on evidence: same pack,
same prompts, same documents per pillar, only the model changes (`docs/runbooks/COMPARE_JUDGES.md`).

Until now nothing had been run on a real model. This record holds the first measurements. They cover one
provider, so they inform the decision; they do not make it.

## What was run
- Pack: the fictional 45-document Aamar Mach pack (SYNTHETIC; no client data), with its engagement term list
  in force (`tests/evals/realistic/aamar_mach/engagement_terms.yaml`), so the models saw the text a model
  would be given in a real engagement: shape rules plus the client's own names replaced.
- Code: branch `claude/gate-b-engagement-terms` at `aaf29b2` (judge prompt with the assessor rubric,
  signal-centred excerpts, eight documents per pillar, 60,000 characters per call).
- Models: Gemini on Vertex AI, `global` location, temperature 0, through Application Default Credentials in a
  dev project. Egress was enabled in that one shell only.
- 15 calls and 285,068 input tokens per run, identical for every model (the selection is deterministic).

## Results

| Run | Exact | Over-claims | Under-claims | Weaknesses surfaced | Posture score | Seconds | Cost (USD, list price, see note) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Answer key | 59 / 59 | 0 | 0 | 41 / 41 | | | |
| Rules only | 46 (78.0%) | 7 | 6 | 85.4% | 66.0 | 60 | 0 |
| gemini-3.8-flash, run 1 | **52 (88.1%)** | 7 | **0** | 92.7% | 71.3 | 749 | 0.25 |
| gemini-3.8-flash, run 2 | **52 (88.1%)** | 7 | **0** | 92.7% | 71.3 | 621 | 0.25 |
| gemini-3.5-flash, run 1 | 51 (86.4%) | **5** | 3 | **97.6%** | 67.3 | 437 | 0.51 |
| gemini-3.5-flash, run 2 | not completed | | | | | | |
| gemini-3.5-flash-lite, run 1 | 40 (67.8%) | 19 | 0 | 90.2% | 81.0 | 175 | 0.11 |
| gemini-3.5-flash-lite, run 2 | 42 (71.2%) | 17 | 0 | 90.2% | 80.3 | 142 | 0.11 |

The second gemini-3.5-flash run was started twice and both times the second of its 15 requests never
returned (13 and 8 minutes); both were stopped. The cause was not found. The adapter had no request timeout;
it has one now (`READINESS_LLM_REQUEST_TIMEOUT_SECONDS`, default 300). So gemini-3.5-flash has one data point
and its stability is unmeasured.

Cost note: input and answer tokens at Google's list price on 2026-12-10 (`config/llm_pricing.yaml`).
Thinking tokens, which Google bills as output, were not counted by the adapter in these runs, so the true
figure is higher; the adapter now counts them. The billing report of the project is the authority.

Where each judge still disagrees with the key (all `partial` in the key):

| Check | Rules | 3.8 Flash (both runs) | 3.5 Flash (run 1) |
|---|---|---|---|
| NS-PER-02 WAF and DDoS protection | | over | over |
| NS-SEG-03 Management plane isolated | over | over | over |
| CR-CMP-01 Complete server / VM inventory | over | over | over |
| AI-INT-02 API gateway | over | over | |
| AI-INT-03 Managed AI/ML platform | over | over | |
| AI-SEC-01 Least-privilege identities for agents | | over | |
| AI-SEC-02 Secrets management | | over | over |
| CR-NET-04 | | | over |
| CR-SEC-02, CR-SEC-04, CR-COS-03 | | | under |
| NS-SEG-04, NS-DET-03, CR-COS-05 | over | | |
| NS-PER-01, NS-DET-04, CR-CMP-03, AI-INT-04, AI-GOV-03, AI-SEC-05 | under | | |

## What the numbers say
1. **A capable model is worth having.** Both Flash models lift exact agreement from 78% to 86-88%, close to
   the ceiling the key's own confidence marks imply (about 90%), and surface more of the documented weaknesses.
2. **gemini-3.8-flash removes every under-claim and is stable.** Two runs gave the same 59 verdicts. It does
   not reduce over-claims: seven before, seven after, three of them new. Over-claims are the costly error.
3. **gemini-3.5-flash over-claims least** (five) but trades that for three under-claims, costs twice as much,
   has no introductory price, and stalled on two of three attempts.
4. **gemini-3.5-flash-lite must not be used as the judge.** It passes 17 to 19 checks the key holds at
   PARTIAL: worse than the rules alone, whatever it costs.
5. **Three checks are over-claimed by every reader**, rules and models alike: NS-SEG-03, CR-CMP-01 and
   NS-PER-02 (two of three). Either the documents support `met` more than the key allows, or the check
   questions do not ask about the weakness the key had in mind. That is a question for the key and the check
   wording (SCR-04), not for the model.
6. A guard that forbids the model from raising a check the rules hold at PARTIAL was considered and rejected:
   it would fix three over-claims and bring back all six under-claims, because the rules hold those at PARTIAL
   for the same reason.

## Decision
**None yet on the default.** LLM-07 asks for Gemini against Claude, and Claude has not been run: it needs an
Anthropic key and is paid outside the Google credit. Until it is:

- the default in code stays `mock` and egress stays off (unchanged, and not affected by this record);
- **if a Gemini judge is needed before the comparison is complete, use `gemini-3.8-flash`**: best exact
  agreement measured, no under-claims, reproducible, lowest cost of the usable models; expect it to pass about
  seven checks an assessor would hold at PARTIAL, and say so in the report's method note;
- `gemini-3.5-flash-lite` is ruled out as a judge;
- no model sees a client pack until the redaction review for that pack is recorded
  (`docs/runbooks/REDACTION_REVIEW.md`, GRD-04).

## To close LLM-07
1. Run `claude-sonnet-5-5` and `claude-opus-5-5` twice each with the same command
   (`docs/runbooks/COMPARE_JUDGES.md`), plus one stronger Gemini (`gemini-4-argon`) for a ceiling.
2. Read the rationales of the three shared over-claims and settle them in the key or the check wording.
3. Replace this record with the decision, or change its status to accepted with the table completed.

## Consequences
- One pack is one data point. A model that fits this key may not fit a real client's pack; SCR-04 repeats
  the measurement on real, anonymised packs once the rehearsal is accepted.
- A judge run takes 7 to 12 minutes on a 45-document pack (15 sequential calls). The API's background jobs
  cover that; the synchronous endpoint will time out behind most load balancers.
- The introductory price of `gemini-3.8-flash` ends on 2026-12-31 and doubles; `config/llm_pricing.yaml`
  says so and must be updated then.
