# Guardrails

Each guardrail lists where it is implemented and how to prove it still works. Add a row whenever you add one.

## In code (runtime)

| Guardrail | Implemented in | How to test |
|---|---|---|
| Egress is off by default; a real model cannot be constructed without `READINESS_ALLOW_LLM_EGRESS=true` | `config.Settings.require_llm_egress`, `adapters/registry.make_llm`, `guardrails/policy.GuardedLLM.__init__` | `tests/test_pipeline.py::test_egress_guardrail_blocks_real_provider` |
| Every prompt is redacted before it reaches a provider | `guardrails/policy.GuardedLLM.generate_structured` | `tests/test_pipeline.py::test_llm_judge_uses_guarded_mock` asserts no fixture identifiers appear in prompts |
| Document text is delimited and declared untrusted in the system prompt | `guardrails/policy.UNTRUSTED_PREAMBLE`, `wrap_untrusted` | same test asserts the preamble is present |
| Model output must match a pydantic schema; free text is rejected | `ports.LLMProvider.generate_structured`, adapters | adapter unit tests with fake clients (`LLM` epic) |
| Secrets (keys, tokens, private keys, passwords, connection strings) are always masked, in every redaction mode | `config/redaction.yaml` rules with `kind: secret`; `Redactor.redact` | `tests/test_redaction.py::test_off_mode_still_masks_secrets` |
| Identifiers are pseudonymised with a stable per-run map that never leaves the process | `guardrails/redaction.Redactor` | `tests/test_redaction.py::test_pseudonymize_is_stable_and_masks_secrets` |
| Scoring runs on redacted text, so reports cannot contain hidden identifiers | `pipeline.run_assessment` (redaction happens before scoring) | `tests/test_pipeline.py::test_end_to_end_offline` asserts fixture IPs and e-mails are absent from the report |
| Evidence snippets are off unless explicitly requested | `Settings.include_evidence_snippets=False`, `--snippets` | `tests/test_scoring.py::test_snippets_only_when_requested` |
| Migration wave tables carry a system label and the configured signal as the reason, never row text: only tables with a host (or application) column are read, the label is that column's cell from the redacted row (60 characters at most), and a share-safe report replaces every label by `system-NNN` (REC-07) | `recommend/waves.plan_waves` runs after redaction in `pipeline.run_assessment` | `tests/test_waves.py::test_opaque_labels_carry_no_cell_text`, `::test_share_safe_wave_table_uses_document_labels`; `tests/evals/test_realistic.py` asserts no company, person, host or system name in a share-safe report of the realistic pack |
| Stated weaknesses are reported by the configured phrase and the document name; the sentence itself appears only when the run asked for evidence snippets (SCR-11) | `scoring/engine.stated_gaps`, `report/markdown.stated_weaknesses` | `tests/test_scoring.py::test_a_stated_weakness_holds_a_control_check_at_partial_and_is_listed` |
| Audit log stores metadata only; content-sized strings are refused | `guardrails/audit.AuditLog.event` | `test_end_to_end_offline` asserts secrets never appear in `audit.jsonl` |
| Pseudonym map is written only for local provider runs and marked `.local.json` (git-ignored pattern) | `pipeline.run_assessment` | `test_end_to_end_offline` |
| Share-safe rendering for reports that leave the tenant: redaction forced to `mask` (no reversible tokens, no mapping file), snippets forced off, every document name replaced by an opaque `doc-<hash>` label; the label-to-name map is written only to `audit.jsonl` | `Settings.share_safe`, `pipeline.run_assessment`, `guardrails/redaction.share_safe_ref`, CLI `--share-safe`, API `share_safe` on `POST /assessments`, `/assessments/upload`, `/jobs`, `/jobs/upload` | `tests/test_pipeline.py::test_share_safe_report_hides_names_and_pseudonyms`, `tests/test_api.py::test_share_safe_flag_on_api`, `tests/test_cli.py::test_assess_share_safe_flag` |
| Names only the operator can know (the client, its brands, sites, people, hosts) are replaced in document text, document names and every prompt, in every redaction mode, after the shape rules and never inside a placeholder; all spellings of a name share one pseudonym; the audit log and the report carry counts, never the names; patterns are accepted from the operator's file only, never from a request (GRD-13) | `guardrails/terms.EngagementTerms`, `Redactor._apply_terms` / `redact_name`, `pipeline.engagement_terms`, CLI `--terms-file` / `--term`, API `engagement_terms`, `READINESS_ENGAGEMENT_TERMS_FILE` | `tests/test_engagement_terms.py`; `tests/evals/test_realistic.py::test_engagement_terms_keep_every_listed_name_out_of_prompts_and_reports` (no listed name in any prompt, document name or report of the realistic pack; verdicts unchanged) |
| A share-safe report does not say where the documents came from: `extra.source_uri` is omitted, as document names and uris already were | `pipeline.run_assessment` | `tests/test_pipeline.py::test_share_safe_report_hides_names_and_pseudonyms` |
| Local source cannot escape its root; symlinks resolved and checked | `adapters/sources/local_fs.LocalFolderSource` | unit test to add under `ING` epic |
| Blob store keys cannot escape the store root | `adapters/storage/local.LocalBlobStore._path` | unit test to add under `GRD` epic |
| Upload file names are reduced to a basename; oversize uploads rejected | `api/app.create_from_upload` | `tests/test_api.py` |
| Source schemes are allow-listed | `Settings.allowed_source_schemes`, `registry.make_source` | manual: set the list to `["file"]` and request `gs://` |
| A request body cannot make the server read its own disk or another tenant's data: `file` sources only inside `READINESS_API_FILE_ROOTS` (empty by default), the deployment's own buckets refused, the workspace never a source on any surface, ids validated, errors without server paths (GRD-10) | `api/app._check_request_source`, `registry.make_source`, `LocalFolderSource(exclude=...)`, `profiles.load_profile` | `tests/test_api.py::test_request_cannot_read_server_paths_or_other_tenants`, `::test_own_buckets_are_never_a_source` |
| Drive source requests the read-only scope only | `adapters/sources/gdrive.GoogleDriveSource.SCOPES` | code review; the scope string is a constant |
| API needs a bearer token unless explicitly disabled; constant-time compare | `api/app.auth` | `tests/test_api.py::test_api_requires_token_when_enabled` |
| Document size and text length caps | `Settings.max_doc_bytes`, `max_text_chars`; `ingestion/extract.extract_text` | `tests/test_pipeline.py` (truncated flag) |
| Tenant prefix on every output path and key | `pipeline.run_assessment`, `api/app._run` | `tests/test_api.py` round trip |
| Questionnaire answers are stored under the tenant prefix, redacted and scored like any document, and only their answer text is scored (quoted questions and titles are not evidence); the audit log gets counts only | `questionnaire.store_answers`, `questionnaire.evidence_text`, `pipeline.ingest` | `tests/test_questionnaire.py` (audit has no answer text; a negative answer stays NO EVIDENCE; purge removes the file) |

- **Web UI (`/`) adds no data path.** `src/readiness/api/static/index.html` calls the same authenticated endpoints as any client; uploads go to a temporary directory that is deleted after the run, and the only thing kept in the browser is the API token in `sessionStorage` (cleared when the tab closes).

- **Optional LLM classifier is opt-in and guarded.** With `READINESS_USE_LLM_CLASSIFIER=true` only documents the keyword classifier is unsure about (confidence below 0.6) are sent, as one batch of redacted 1,500-character samples wrapped as untrusted data through `GuardedLLM`; a model verdict replaces the keyword class only when it is more confident. Off by default, like the judge (`src/readiness/ingestion/classify.py`).

- **Token and cost accounting, numbers only.** `GuardedLLM` records model, input, output and prompt-cache tokens on every `llm.ok` audit event and totals them into `report.extra["llm_usage"]` and the `run.end` event, with a list-price estimate from `config/llm_pricing.yaml` (null for unknown models). Prompts and responses are never logged.

- **Fewer documents reach the model, chosen deterministically.** The judge sees at most `READINESS_JUDGE_MAX_DOCS_PER_PILLAR` (default 8) documents per pillar, the best-ranked by signal hits for that pillar's checks; a document with no hit for the pillar is never sent, and the same pack always yields the same selection (`scoring/engine.rank_documents`, `tests/test_judge_preselection.py`). The cacheable prompt prefix (system prompt, preamble, check list) never contains document text; document text only appears in the user turn after the cache breakpoint.

- **Long documents reach the model as excerpts.** A document larger than its share of the judge budget is sent as its opening plus the passages around the pillar's signals, sampled across the whole document (`scoring/engine.evidence_excerpt`, LLM-07); never more than the budget, and always after redaction (`tests/test_judge_preselection.py::test_excerpt_keeps_the_head_and_the_passages_around_signals_from_the_whole_document`).

## In CI and the repo

| Guardrail | Implemented in | How to test |
|---|---|---|
| Client data directories and secret file patterns are ignored by git | `.gitignore` | `git check-ignore data/x.pdf .env infra/terraform/gcp/envs/dev.tfvars` |
| Tracked files are scanned for client-data-like content | `scripts/check_no_client_data.py` (in `make check`, Cloud Build, GitHub Actions) | `uv run python scripts/check_no_client_data.py` |
| Tracked files are scanned for account-specific values | `scripts/check_portability.py` | `uv run python scripts/check_portability.py` |
| The package cannot reach client systems: no scanning, remote-access or protocol-client library in `pyproject.toml` or `uv.lock`; under `src/readiness` (parsed, so imports inside functions and aliases are seen, GRD-11) no `socket`/`subprocess`/`ctypes`, no `os.system`/`popen`/`exec*`/`spawn*`, no `eval`/`exec`, no dynamic import of a computed name, and no general HTTP client outside `adapters/`; registry schemes limited to document stores; no network tooling in the image (ADR-20261103) | `scripts/check_no_system_access.py` (in `make check`, Cloud Build, GitHub Actions) | `tests/test_repo_policy.py`; `uv run python scripts/check_no_system_access.py` |
| Secret scanning on every push and before every commit | `.gitleaks.toml`, `.pre-commit-config.yaml`, `cloudbuild.yaml` step `secret-scan`, `.github/workflows/ci.yml` job `secrets` | `make secrets-scan` |
| Every check must have a recommendation and valid CCM ids | `tests/test_config_profiles.py` | `make test` |
| Security-sensitive paths need the security owner's review | `.github/CODEOWNERS` | GitHub branch protection |
| Same quality gate in Cloud Build and GitHub Actions, so no single CI is a bypass | `cloudbuild.yaml`, `.github/workflows/ci.yml` | both green on the PR |
| Deployments do not happen from a green build by accident | `_DEPLOY=false` default substitution | Cloud Build log shows "deploy skipped" |

## In infrastructure (Terraform)

| Guardrail | Implemented in |
|---|---|
| Buckets: uniform access, public access prevention enforced, versioning, 90-day lifecycle, optional CMEK | `infra/terraform/gcp/main.tf` |
| Dedicated runtime and build service accounts with bucket-scoped roles | `main.tf` |
| Cloud Run not public by default, ingress internal and load-balancer only, secrets mounted from Secret Manager | `main.tf` |
| Secret values never pass through Terraform (shells only) | `main.tf`, runbook |
| Optional budget alert | `main.tf` |

## In process

| Guardrail | Where |
|---|---|
| Provider checklist must be completed before egress is enabled | `docs/security/LLM_PROVIDER_CHECKLIST.md` |
| Data handling rules for analysts | `docs/security/DATA_HANDLING_POLICY.md` |
| Client-facing statement of where the tool runs and what it can reach | `docs/security/DEPLOYMENT_POSTURE.md` |
| Incident procedure | `docs/runbooks/INCIDENT_DATA_LEAK.md` |
| Agent and contributor rules | `CLAUDE.md`, `AGENTS.md`, `CONTRIBUTING.md` |

## Guardrails we deliberately do not have yet

| Gap | Why not yet | Story |
|---|---|---|
| Automatic named-entity (person, organisation) detection | Needs Presidio or a model; regex cannot do it reliably. The `pii` extra is declared but unused. The engagement term list (GRD-13) hides every name the operator lists: on the fictional 45-document pack an 81-entry list replaced 14,596 occurrences in text and file names (organisation and document ids 1,710, people 1,050, brands and in-house systems 1,085, sites 5,947, hosts 4,530, project ids 127, local suppliers 147) with the verdicts unchanged. What it cannot do is find a name nobody listed, so a real model sees client text only after the review in `docs/runbooks/REDACTION_REVIEW.md` is recorded for that pack | GRD-04, GRD-05 |
| Output filtering of model responses for leaked data | Rules-first scoring limits exposure; add when the LLM judge is enabled in production | `GRD` epic |
| Per-tenant API tokens and per-tenant buckets | One deployment per client is the recommended pattern today | `GRD` epic |
| Rate limiting and WAF in front of the API | Cloud Run IAM is sufficient while the API is internal | `API` epic |
| Central shipping of the audit log and alerting | Needs the deployment to exist first | `INF` epic |
| SBOM and dependency review | Lockfile is pinned; automate once CI is stable | `INF` epic |
| Encrypting local `workspace/` | Relies on analyst disk encryption today | not planned |
