# Roadmap

Phases are sequential in intent but stories inside a phase run in parallel. The tracker
(`docs/planning/TRACKER.md`) is the live state; this file explains the why and the exit criteria.

## Where we are (review of 2026-12-01)

The features of Phases 0 to 5 are largely built (63 of 81 stories), but the two stories that prove the
core works on real material, SCR-04 and GRD-04, were never closed. The first run on a realistic
45-document pack (a fictional company, written to look like a client's submission) showed why that
matters: 57 of 59 checks passed on keyword mentions alone, weaknesses the documents state themselves
were ignored, and the migration-wave table counted prose lines as systems. A security review on the
same day found a cross-tenant read through `source_uri` and document text in a share-safe report.

So the order of work changes. **Two gates come before any other open story.** Nothing else is started
until Gate A is passed, and no client document is assessed on a hosted deployment until Gate B is.

| Order | Phase | Name | Goal | Status |
|---|---|---|---|---|
| 1 | 6 | **Gate A: validity** | The score on a realistic pack agrees with an independent answer key | in progress |
| 2 | 7 | **Gate B: client-ready security** | A client security team can accept the hosted tool as it stands | in progress |
| 3 | 1 | MVP for one analyst | A single analyst assesses a real folder end to end | its 12 remaining stories are done; SCR-04, GRD-04 and LLM-02 moved to the gates |
| 4 | 2 | Cloud ingestion and multi-tenant | Drive, GCS and SharePoint sources; more than one tenant | open: ING-04, ING-11, MIG-01 |
| 5 | 4 | Agentic-AI depth and product polish | Missing-document checklist, run-to-run comparison, agent evals | open: REC-08, API-08, AGT-05, SCR-06 (deferred) |
| 6 | 5 | Hardening and commercial | SSO, billing, support | API-05 deferred until a client asks |
| later | 3 | Recommendations depth and AWS | Bedrock, App Runner, S3, provider switch drill | **deferred**: AWS waits for a client that needs it |
| done | 0 | Foundation | Engine, surfaces, infrastructure as code and guardrails | done (v0.2.0) |

## Gate A (phase 6): validity

Goal: a consultant can defend every verdict in the report against the documents it came from.

| Story | Why |
|---|---|
| SCR-10 answer key for a realistic pack, agreement measured in CI | without a key, "better scoring" is an opinion |
| SCR-11 evidence quality: home document classes, incidental mentions, stated gaps | a VPN product in a licence sheet is not evidence of secure remote access; an overdue review is a finding |
| ING-10 classifier weighs titles above body keywords | a firewall rule set was classed "identity"; SCR-11 depends on the class being right |
| REC-07 wave planner reads tabular rows only | 1,930 "systems" for a 202-server estate; row text leaked into the report |
| LLM-07 provider comparison against the key, LLM-02 Claude verified | the rule engine has a ceiling; the judge is what reads meaning, so pick it on evidence |
| SCR-04 tune on real anonymised packs | rehearsed on the fictional pack first, real packs once the rehearsal is accepted |

Exit criteria: agreement with the answer key is published per release and cannot fall in CI; no check
passes on a mention outside its home document classes; every weakness the key lists for a check is either
reflected in the verdict or shown in the report; a default model provider is chosen in an ADR.

## Gate B (phase 7): client-ready security

Goal: the hosted tool can be handed to a client's security team for review.

| Story | Why |
|---|---|
| GRD-10 `source_uri` cannot reach server paths or another tenant's data | found on 2026-12-01: any token holder could read another tenant's stored reports and answers |
| REC-07 (above) share-safe report carries no document text | found on 2026-12-01 |
| GRD-11 system-access check parses the code | the import-line check missed `os.system`, dynamic imports and HTTP clients |
| INF-11 dependency-bump safety net | a dependency update must not change what the tool reads from a document |
| GRD-04, GRD-05, GRD-13 redaction reviewed; names of people, organisations, sites and hosts covered | regex rules do not catch names: the rehearsal on the fictional pack left the company name in 642 places. Required before any real model sees client text |
| INF-04 IAP, GRD-06 egress perimeter, INF-08 monitoring | no public endpoint, no unexpected egress, and somebody is told when it breaks |
| GRD-12 independent security review, GRD-07 self-assessment | outside eyes before the first client |

Exit criteria: the cross-tenant and share-safe tests are in CI; a real model is enabled only after GRD-04
is signed off in an ADR; the independent review has no open high finding.

## Added to the backlog by the review

| Story | Why |
|---|---|
| ING-11 SharePoint / OneDrive source | where most small and mid-sized businesses keep these documents |
| REC-08 requested-document checklist | tells the client which expected documents are missing, before scoring |
| API-08 run-to-run comparison | the vision promises "the score moves for the right reasons" |

The sections below describe the original phases; their stories keep their phase number in the tracker.

## Phase 0: Foundation (done)

Goal: a product skeleton that someone new can run, read and extend in a day.

Delivered in this commit: hexagonal core (`src/readiness`), three scoring domains, recommendation
catalog, CSA CCM v4.1 catalog, redaction and egress guardrails, CLI and API, ADK wrapper,
Dockerfile, `cloudbuild.yaml`, Terraform for GCP plus an AWS skeleton, planning and security docs,
test suite that runs offline.

Exit criteria: `make check` green; `cloudbuild.yaml` passes without cloud resources; every check has
a recommendation; no secret or identifier from fixtures reaches a report or a log.

## Phase 1: MVP usable by one analyst

Goal: one analyst runs a real assessment end to end.

Epics: ING, SCR, LLM, INF, GRD.

| Story | Why |
|---|---|
| INF-02 first green Cloud Build run on the existing trigger | done |
| INF-03 Cloud Run deploy with `_DEPLOY=true` | prove the deploy path |
| LLM-01 Gemini judge verified end to end on Vertex | first real model call under the guardrails |
| SCR-04 tune signals against three real (anonymised) document packs | the rule engine was written against synthetic docs |
| GRD-04 review redaction output on a real pack before enabling egress | the policy gate before any model sees data |

Exit criteria: a report produced from a real folder is accepted by an analyst as a first-day draft;
Cloud Build green on `main`; egress enabled only after the GRD-04 review is recorded in an ADR.

## Phase 2: Cloud ingestion and multi-tenant

Goal: clients' folders are read where they already live, and more than one tenant can be served.

Epics: ING, API, INF, AGT, GRD.

| Story | Why |
|---|---|
| ING-04 Google Drive source verified on a live Drive | V1's primary input |
| ING-05 GCS source verified | the cloud-native path |
| INF-04 IAP in front of Cloud Run | no public endpoint |
| API-02 per-tenant tokens and report keys | isolation |
| AGT-02 deploy the ADK agent to Agent Engine | continue the V1.1 path |
| GRD-06 VPC Service Controls or equivalent egress perimeter | defence in depth |

Exit criteria: two tenants assessed from Drive in the same deployment with no cross-tenant access;
the chat agent returns the same scores as the CLI.

## Phase 3: Recommendations depth and AWS

Goal: recommendations are specific enough to estimate, and the tool is credible on AWS.

Epics: REC, LLM, INF, MIG.

| Story | Why |
|---|---|
| LLM-03 Amazon Bedrock adapter | model access on AWS |
| INF-06 validate the AWS skeleton and add App Runner | second deployment target |
| REC-03 catalog expansion with sizing hints and documentation links | actionable actions |
| REC-04 rough cost bands per option | the question every client asks |
| MIG-02 Terraform state move drill | prove the migration playbook |

Exit criteria: the same report renders with AWS-first options; an AWS deployment serves the API.

## Phase 4: Agentic-AI readiness depth and product polish

Goal: the tool is pleasant to use without a terminal and the judge is measurably good.

Epics: API, SCR, AGT, REC.

| Story | Why |
|---|---|
| API-03 web UI (upload, progress, report view) | non-technical users |
| API-04 PDF export | client deliverable |
| SCR-05 evaluation set of 20 synthetic packs with expected scores | regression safety for the judge and the rules |
| AGT-03 questionnaire round trip (answer discovery questions, re-score) | the V1 "assisted discovery" flow |
| SCR-06 agentic-AI domain reviewed with two external practitioners | the newest domain needs outside eyes |

Exit criteria: an analyst completes an assessment and a questionnaire round without the CLI; judge
accuracy on the evaluation set is tracked per release.

## Phase 5: Hardening and commercial

Goal: safe to sell and safe to run for others.

Epics: GRD, API, INF, DOC.

| Story | Why |
|---|---|
| GRD-07 SOC2-style control mapping of the tool itself using its own checks | eat the dog food |
| API-05 SSO for the UI and API | enterprise access |
| INF-07 staging and prod environments with separate projects | release safety |
| DOC-05 support and incident process | obligations to clients |

Exit criteria: the tool scores itself above grade B on `security_only`; a paying customer onboarded.

## How V1 and V1.1 map to this

| V1 / V1.1 piece | Where it lives now |
|---|---|
| Google Agent Platform workflow (`legacy/v1_agent_platform/`) | the pipeline in `src/readiness/pipeline.py`; nodes became stages |
| Drive folder id or URL parsing | `adapters/sources/gdrive.py` (`parse_folder_id`) |
| "Ingestion and Semantic Discovery" | `ingestion/extract.py` + `ingestion/classify.py` |
| "Footprint Sufficiency Evaluator", 5 pillars, 20 points each | `config/scoring/cloud_readiness.yaml` pillars; the confidence score is now **evidence coverage** |
| 70% sufficiency gate | `thresholds.high_confidence_coverage` in every profile |
| "CCM Network Controls Curator" (IS-03, 06, 07, 08, 09) | `ccm:` mappings on checks (CCM v4.1 uses the `I&S` prefix) and the discovery items with CAIQ questions |
| "Dynamic Discovery Questionnaire" | Phase 4, AGT-03 |
| "GCP Roadmap Generator" with waves | `gcp_migration` profile plus recommendation options; wave planning is REC-05 |
| V1.1 ADK agents (`legacy/v1.1_adk/`) | `agents/adk_app.py`, a thin wrapper over the same engine; the `global` location fix is kept |
