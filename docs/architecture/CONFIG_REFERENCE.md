# Configuration reference

Field-by-field reference for the YAML under `config/`. Values are validated by the pydantic models in
`src/readiness/scoring/profiles.py`, `src/readiness/recommend/engine.py` and `src/readiness/recommend/waves.py`;
an unknown field or a wrong type fails at load time. `config/README.md` is the short orientation; this page is the contract.

## Where configuration is loaded from

`readiness.config.resolve_default_config_dir` picks the first directory that contains a `profiles/` folder:

| Order | Location | Case |
|---|---|---|
| 0 | `READINESS_CONFIG_DIR` | explicit override (Docker image sets it to `/app/config`) |
| 1 | `<repo>/config` | checkout, developer machine, Cloud Run image |
| 2 | `<parent of the package>/config` | Agent Runtime bundle: `/app/readiness` next to `/app/config` |
| 3 | `readiness/_bundled_config` | wheel installed with `pip`; copy force-included at build time |

Profiles, domains, the catalog and `redaction.yaml` are all read from that one directory
(`Settings.config_dir`). The CSA CCM catalog is package data (`src/readiness/data/ccm_v4.1.json`), not config.

## Profile (`config/profiles/<id>.yaml`)

| Field | Type | Default | Meaning |
|---|---|---|---|
| `id` | string | required | Selected with `--profile`; should equal the file name |
| `name` | string | required | Shown in `readiness profiles` and the API |
| `version` | string | `"1"` | Printed in the report header as `profile_version` |
| `description` | string | `""` | Informational |
| `domains` | list of `{id, weight}` | required | Which `scoring/<id>.yaml` files to run and their relative weights |
| `thresholds` | map of number | see below | Grade boundaries and the confidence gate |
| `rules` | object | see below | Signal evaluation rules |
| `target_providers` | list of string | `[gcp, aws, oss]` | Preference order for recommendation options; providers not listed are dropped, `process` is always kept and listed last |
| `max_recommendations` | integer | `40` | Truncates the prioritised list (actions and discovery items together) |
| `pillar_weight_overrides` | map of `{domain_id: {pillar_id: number}}` | `{}` | Replaces the `weight` of the named pillars for this profile only; unlisted pillars keep the domain's weight |
| `migration_waves` | boolean | `false` | Derive migration waves from inventory documents with `recommendations/waves.yaml` and add them to the report (`gcp_migration` sets it) |

`pillar_weight_overrides` is validated at load time: every domain id must appear in `domains`, every
pillar id must exist in that domain's `scoring/<id>.yaml`, and every weight must be greater than zero.
`readiness.scoring.profiles.load_domains` applies the overrides to the loaded `DomainDef`s, so the
domain score, coverage, recommendation priority (`base` below) and the pillar weight printed in the
report all use the overridden value. The domain file on disk is never changed. The shipped
`healthcare`, `finance` and `public_sector` profiles use this to express their compliance emphasis.

`thresholds` defaults: `high_confidence_coverage: 70`, `grade_a: 85`, `grade_b: 70`, `grade_c: 50`.
Grades use `>=`: A at or above `grade_a`, B at or above `grade_b`, C at or above `grade_c`, else D.
`high_confidence_coverage` is used by the report and the web UI only, to decide whether to show the
"collect more evidence first" warning; it does not change any score.

`rules` fields:

| Field | Type | Default | Meaning |
|---|---|---|---|
| `met_min_signals` | integer | `2` | Distinct weak signals needed for MET when no strong signal matched |
| `partial_points_ratio` | number | `0.5` | Share of a check's points awarded for PARTIAL |
| `negative_overrides` | boolean | `true` | A negative signal match forces NOT_MET, subject to `negative_with_evidence` |
| `negative_with_evidence` | `partial` or `not_met` | `partial` | A negative statement beside enough evidence of the control outside that statement is an exception: PARTIAL. `not_met` makes any negative a FAIL (SCR-11) |
| `outside_home_docs` | `no_evidence`, `partial` or `full` | `no_evidence` | What signals found only outside a check's home documents are worth when the pack has home documents for it (SCR-11) |
| `without_home_docs` | `no_evidence`, `partial` or `full` | `partial` | The same, when the pack has no home document for the check at all |
| `stated_gap_min_hits` | integer | `1` | Stated weaknesses (`gap_language.yaml`) needed to hold a `control` check at PARTIAL instead of MET; `0` switches the rule off |
| `llm_override_min_confidence` | number | `0.6` | Minimum confidence for an LLM verdict to replace the rule verdict |
| `dedupe_by_product` | boolean | `true` | Merge actions whose preferred option shares a product family into one action listing every check it closes (see *Product-family merge*) |
| `max_cost_band` | `none`, `low`, `medium`, `high` or unset | unset | Drop catalog options whose `cost_band` is above this one; unset keeps every option (see *Cost bands*). `public_sector` sets `medium` |

## Domain (`config/scoring/<id>.yaml`)

| Field | Type | Default | Meaning |
|---|---|---|---|
| `id` | string | required | Referenced from profiles |
| `name` | string | required | Report heading |
| `version` | string | `"1"` | Informational |
| `description` | string | `""` | Informational |
| `pillars` | list of pillar | required | At least one |

Check ids must be unique across the whole domain; duplicates fail validation.

### Pillar

| Field | Type | Default | Meaning |
|---|---|---|---|
| `id` | string | required | Used in results and recommendation records |
| `name` | string | required | Report heading |
| `weight` | number | required | Relative weight inside the domain; tests require it to be positive |
| `description` | string | `""` | Informational |
| `checks` | list of check | required | |

The pillar maximum is the sum of its checks' `points`; it is never written in the file.

### Check

| Field | Type | Default | Meaning |
|---|---|---|---|
| `id` | string | required | Prefix by domain: `NS-`, `CR-`, `AI-`; must have a catalog entry |
| `title` | string | required | Shown in the report |
| `points` | number | `5` | Awarded in full for MET, times `partial_points_ratio` for PARTIAL, else 0 |
| `ccm` | list of string | `[]` | CSA CCM v4.1 control ids; each must exist in the catalog; their CAIQ questions become discovery questions |
| `signals` | list of string | `[]` | Weak evidence; each distinct entry that matches counts once |
| `strong_signals` | list of string | `[]` | One match is MET on its own; also counts as a distinct signal |
| `negative_signals` | list of string | `[]` | A match is NOT_MET when `negative_overrides` is true; recorded in evidence as `NEGATIVE:<signal>` |
| `doc_classes` | list of string | the pillar's | Home documents: the classes of document that describe this control. Also a pillar field; a check without its own inherits the pillar's. Signals elsewhere are mentions (`rules.outside_home_docs`, `rules.without_home_docs`) |
| `asks_for` | `control` or `artefact` | `control` | `artefact`: the check asks whether a register or inventory exists; stated weaknesses are listed but do not lower it |
| `question` | string | `""` | Question for the LLM judge; the title is used when empty |
| `tags` | list of string | `[]` | Free-form, unused by the engine |

Valid `doc_classes` values are the `DocClass` enum: `architecture`, `network`, `security_policy`,
`compliance_audit`, `inventory`, `data_storage`, `identity`, `backup_dr`, `contract_license`, `ai_ml`,
`operations`, `questionnaire`. Documents classified `irrelevant` or with empty text are never searched.
`questionnaire` is assigned by the pipeline to stored questionnaire answers (`readiness answer`,
`POST /assessments/{id}/answers`); such documents are home evidence for every check, and only their answer
text is scored. An unknown class name fails at load. A document has a primary class and, when other classes
score at least half as much, secondary classes (`ExtractedDocument.classes`, ING-10); it is a home document of
a check when any of them is listed. The classifier weighs the file name six times a body keyword.

### Signal matching

A signal containing any of the characters `\ [ ] ( ) . * + ? |` is compiled as a regular expression.
Any other signal is matched as `\b<escaped text>\b`. Both are case-insensitive and search the whole
redacted text of each document. Evidence is capped at eight hits per check and snippets (80 characters
each side of the match) are included only when `READINESS_INCLUDE_EVIDENCE_SNIPPETS=true` or `--snippets`.

### Status rules (in this order)

"Evidence" below means signals in home documents (all signals when the rule in force is `full`). "Passes" means
a strong signal, a home document whose title names a signal, or distinct signals >= `met_min_signals`.

| Condition | Status | Confidence recorded |
|---|---|---|
| A negative signal matched, `negative_overrides` is true, and the evidence outside the statements carrying the negative passes (with `negative_with_evidence: partial`) | PARTIAL | 0.55 |
| A negative signal matched and `negative_overrides` is true, otherwise | NOT_MET | 0.6 |
| The evidence passes, the check is a `control`, and home documents state >= `stated_gap_min_hits` weaknesses in the same sentence or row as a signal | PARTIAL | 0.55 |
| The evidence passes | MET | 0.7 |
| At least one signal in a home document | PARTIAL | 0.5 |
| Signals only outside home documents, rule in force is `partial` | PARTIAL | 0.4 |
| Signals only outside home documents, rule in force is `no_evidence` | UNKNOWN | 0.3 |
| Nothing matched | UNKNOWN | 0.3 |

The rule in force is `outside_home_docs` when the pack holds at least one home document for the check, else
`without_home_docs`. Each evidence row carries a `kind`: `signal`, `mention`, `negative` or `gap` (with the
configured phrase in `gap`); `CheckResult.stated_gaps` counts the weaknesses, and the report lists them in
section 3a.

### Stated weaknesses (`config/gap_language.yaml`)

| Field | Type | Default | Meaning |
|---|---|---|---|
| `version` | string | `"1"` | Informational |
| `window_chars` | integer | `160` | How far either side of a signal a statement may reach (20 to 1000) |
| `max_occurrences_per_signal` | integer | `40` | Occurrences of one signal examined per document |
| `phrases` | list of string | `[]` | Ways a document says something is late, missing, excepted or not working; signal syntax; an invalid regular expression fails at load |

A statement is the table row a signal sits in (a line with cell separators), otherwise its sentence plus a
following sentence that refers back ("However, ..."), never more than `window_chars` either side. An absent
file means no gap detection. Agreement of the rules with a human answer key on a realistic pack is measured by
`make eval-realistic` (`tests/evals/realistic/README.md`).

With the LLM judge enabled, each pillar is sent to the model with all its check questions and a selection
of the redacted documents. A verdict replaces the rule result only when its confidence is at least
`llm_override_min_confidence` and its status is not `unknown`; points are recomputed from the new status.

### What the judge sees (environment settings, LLM-06)

| Setting | Default | Meaning |
|---|---|---|
| `READINESS_JUDGE_MAX_DOCS_PER_PILLAR` | `8` | Documents sent per pillar: the best-ranked by the number of distinct signal hits for that pillar's checks (weak, strong and negative signals, each check on its own `doc_classes` pool; ties broken by document name, then id). Documents with no hit for the pillar are never sent. `0` sends every relevant document in source order (the behaviour before LLM-06). |
| `READINESS_JUDGE_BATCH_CHARS` | `60000` | Evidence characters per call. The selected documents each get an even share, never less than 2,000 characters; when they still do not fit (only possible with pre-selection off or a very small budget) the pillar goes out in several calls and the verdicts are merged, a non-`unknown` verdict beating `unknown`, then the more confident one. |
| `READINESS_LLM_PROMPT_CACHING` | `true` | Mark the static prompt prefix as cacheable where the provider SDK supports it (Anthropic `cache_control: ephemeral` on the system block; Gemini has no equivalent wired, see the adapter docstring). No effect on the mock. |

Every judge call is laid out as a system prompt (`JUDGE_SYSTEM`, the pillar's check list, the untrusted-data
preamble) that contains no document text and is byte-identical for every batch of a pillar and every run,
followed by the user turn with the `<document>` blocks. The selection is deterministic: the same pack and
configuration always send the same documents in the same order. On a 100-document synthetic pack the
default settings cut the judge's input tokens by about 86% against pre-selection off (see
`tests/test_judge_preselection.py`), with the mock returning no verdicts so no score moves.

`report.extra["llm_usage"]` and the `run.end` audit event carry `cache_creation_input_tokens` and
`cache_read_input_tokens` next to `input_tokens` (0 for providers without a cache); the cost estimate charges
cached tokens at the full input price, so it remains an upper bound.

## Scoring math

Per pillar:

- `points` = sum of awarded check points; `max_points` = sum of check `points`
- `ratio` = `points / max_points`
- `coverage` = checks with status other than UNKNOWN divided by number of checks (unweighted)

Per domain:

- `score` = 100 × Σ(pillar weight × pillar ratio) / Σ(pillar weight), rounded to one decimal
- `coverage` = 100 × Σ(pillar weight × pillar coverage) / Σ(pillar weight)
- `grade` from `thresholds`

Overall:

- `overall_score` = Σ(domain weight × domain score) / Σ(domain weight)
- `overall_coverage` = Σ(domain weight × domain coverage) / Σ(domain weight)

Numeric example with the default profile and the `perimeter` pillar of `network_security` (weight 25,
checks worth 5, 5, 4, 4):

| Check | Status | Points |
|---|---|---|
| NS-PER-01 | MET | 5 |
| NS-PER-02 | UNKNOWN | 0 |
| NS-PER-03 | PARTIAL | 4 × 0.5 = 2 |
| NS-PER-04 | MET | 4 |

Pillar ratio = 11 / 18 = 0.611, pillar coverage = 3 / 4 = 0.75. If a second pillar of weight 25 scored
1.0, the domain score would be 100 × (25 × 0.611 + 25 × 1.0) / 50 = 80.6, grade B. With domain weights
40 / 35 / 25 and the other two domains at 40, the overall score is (40 × 80.6 + 35 × 40 + 25 × 40) / 100 = 56.2.

## Recommendation catalog (`config/recommendations/catalog.yaml`)

Top level: `version` (string, informational) and `recommendations` (list). One entry per check:

| Field | Type | Default | Meaning |
|---|---|---|---|
| `check_id` | string | required | Must match a check id; a check without an entry fails the tests |
| `title` | string | required | Action title in the report |
| `rationale` | string | `""` | One or two sentences on why it matters |
| `effort` | `S`, `M` or `L` | `M` | Relative effort |
| `impact` | `high`, `medium` or `low` | `medium` | Relative impact |
| `options` | list of option | `[]` | Product choices, ordered by the profile's `target_providers` |

Option fields:

| Field | Type | Default | Meaning |
|---|---|---|---|
| `provider` | `gcp`, `aws`, `oss` or `process` | required | Decides ordering and filtering by the profile's `target_providers` |
| `product` | string | required | Product or practice named in the report |
| `url` | string or null | `null` | Official documentation landing page; **required (`https://`) for `gcp`, `aws` and `oss`**. For `process` the most relevant public reference (CSA CCM / STAR, NIST SP 800-xx, NIST AI RMF, CIS Controls, FinOps Framework); `null` only when nothing authoritative fits, and the note must then say "no authoritative reference" |
| `note` | string | required by test | At most 220 characters, neutral, no prices: a sizing hint ("fits up to ...", "needs a team that ...") followed by a sentence starting with `Wrong when` that names the situation in which the option is the wrong choice |
| `family` | string | `""` | Short tag such as `cloud-identity` shared by options that are the same product rollout; see *Product-family merge* |
| `cost_band` | `none`, `low`, `medium` or `high` | required by test | Indicative incremental monthly run cost of the option for a mid-sized organisation; see *Cost bands* |

`test_every_catalog_option_has_docs_link_and_limitation_note` enforces the `url`, `note` and `cost_band` rules.
The Markdown report renders the product as `[product](url)`, then `· cost: <band>`, then the note; the PDF prints
the url in parentheses after the product and ` - cost: <band>` on the same line.

### Cost bands

`cost_band` is the rough **incremental monthly run cost** of adopting the option for that check in a
mid-sized organisation (roughly 200 to 2,000 staff). It excludes implementation effort, which is the
entry's `effort`. The bands:

| Band | Meaning |
|---|---|
| `none` | No recurring cost: process work, open source on existing capacity, a free tier that fits |
| `low` | Under roughly 500 USD per month |
| `medium` | Roughly 500 to 5,000 USD per month |
| `high` | Above roughly 5,000 USD per month |

Bands are indicative, vary by region and usage, and are not a quote; the catalog never carries an exact
price. The rule set used to assign them (process is always `none`; open source is `none` on existing
capacity, `low` with dedicated hosting, `medium` with a dedicated cluster or GPUs; managed services by
their typical scale) is written once in the catalog's header comment, not per option. Options that share
a `family` may carry different bands because each band is what that option adds for its check; a merged
action shows the lead option's band. Every report prints a one-line legend under the actions heading.

With `rules.max_cost_band` set, `recommend()` drops options above the ceiling *before* the preferred
option and the family key are chosen, so the merge follows the affordable option. An action whose options
are all above the ceiling is kept, with no options and the sentence "No option within the cost ceiling
(profile `max_cost_band: <band>`)" appended to its rationale; it is then never merged. Options without a
band (a catalog predating REC-04) are never dropped. The ADK/MCP `top_actions` summary lists each option
with its `cost_band`, as `RecommendationOption.model_dump()` does.

### What the engine produces

| Check status | Record | Content |
|---|---|---|
| MET | nothing | |
| PARTIAL or NOT_MET | action `A-<check id>` | Catalog title, rationale, effort, impact, filtered and ordered options |
| UNKNOWN | discovery `D-<check id>` | "Provide evidence for: <title>", up to six CAIQ questions from the check's CCM controls, effort `S`, impact `medium` |

### Priority math

`base` = lost points × pillar weight × domain weight / 100, where lost points = check `points` minus
awarded points.

- action priority = `base` × impact weight × effort weight, with impact weights `high 1.5`, `medium 1.0`,
  `low 0.6` and effort weights `S 1.2`, `M 1.0`, `L 0.8` (unknown values count as 1.0)
- discovery priority = `base` × 0.5

Example (default profile, `network_security` weight 40, `perimeter` weight 25): NS-PER-02 UNKNOWN loses
5 points, so base = 5 × 25 × 40 / 100 = 50 and the discovery item has priority 25. NS-PER-03 PARTIAL
loses 2 points, base = 20; its catalog entry is effort `M`, impact `medium`, so the action has priority 20.
The list is sorted by priority descending, then id, and cut at `max_recommendations`.

### Product-family merge

With `rules.dedupe_by_product: true` (the default), actions are grouped before sorting by the *family
key* of their preferred option, the first option left after provider-preference ordering and filtering:

`family key` = `<provider>:<family>`, where `family` is the option's `family` tag lower-cased, or, when
the tag is empty, the `product` text lower-cased with whitespace collapsed.

Each group becomes one action. The member with the highest priority is the *lead* and provides the
`id` (`A-<lead check id>`), `check_id`, title, rationale and options; the merged record has:

- `priority` = sum of the members' priorities (one rollout closes all of them)
- `effort` = the largest member effort (`L` > `M` > `S`), `impact` = the largest member impact
- `ccm_controls` = union in first-seen order
- `closes_check_ids` / `closes_titles` = every member's check id and title, lead first

Every action, merged or not, carries `closes_check_ids` (a single-member action lists its own check) and
`family`; the Markdown report prints them as a `Closes:` line under the action. Discovery items are never
merged, actions without options (catalog-less checks or `process`-only entries whose provider was
filtered out) are never merged, and `max_recommendations` is applied after merging.

Example (default profile, `gcp` first, a pillar of weight 25 in `network_security`): NS-IAM-01 NOT_MET
losing 5 points has priority 5 × 25 × 40 / 100 × 1.5 × 1.0 = 75; NS-IAM-02 PARTIAL losing 2 points has
priority 20 × 1.5 × 1.2 = 36. Both prefer a `gcp` option tagged `cloud-identity`, so the report shows one
action "Consolidate on a central identity provider with SSO" with priority 111 and
`Closes: NS-IAM-01 ..., NS-IAM-02 ...`. With the rule off they are two separate actions.

## Migration waves (`config/recommendations/waves.yaml`)

Read only when the profile sets `migration_waves: true`. Validated by `readiness.recommend.waves.WaveConfig`.

| Field | Type | Default | Meaning |
|---|---|---|---|
| `version` | string | `"1"` | Informational |
| `default_wave` | string | required | Wave id for rows that match no signal; must be one of the wave ids |
| `max_rows_per_wave` | integer | `25` | Rows listed per wave in `report.json` and `report.md`; `count` is always the full number |
| `system_columns` | list of string | `[]` | Lower-case header cells that name a host (`hostname`, `server`, ...); a table is read only when its header has one. `header_cells` is accepted as an older name |
| `application_columns` | list of string | `[]` | Used only when no table in the pack has a system column (an application portfolio) |
| `table_hints` | list of string | `[]` | The header must also have one of these cells, or a cell starting with one (`os`, `vcpu`, `site`, ...); empty = no such requirement |
| `waves` | list of wave | required | At least one; ids must be unique |

Wave fields: `id` (string), `name` (string, report heading), `order` (integer, report order and precedence),
`description` (string, printed under the heading), `signals` (list of string, at least one, same syntax as
check signals; an invalid regular expression fails at load).

### How rows are placed

1. Only documents with `inventory` among their classes and non-empty text are read, after redaction.
2. Only tables of systems are read (REC-07): a header row with a cell in `system_columns` and one matching
   `table_hints`, then data rows until a blank line, an XLSX `## sheet:` marker, a line too short to reach the
   system column, or the next header. Cells are split on `|` and tab, or on `,` and `;` for CSV. The system
   label is the cell in the system column, cut at 60 characters. Prose and other tables are ignored.
3. When no table in the pack has a system column, tables with an `application_columns` header are read
   instead. The two kinds are never mixed.
4. The same label counts once, however many sheets and documents list it.
5. Waves are tested in descending `order`; the first wave with a matching signal takes the row and the first
   matching signal in that wave's list is the `reason`. No match: `default_wave` with the reason
   `no signal matched (default wave)`.
6. In a share-safe run every label is replaced by `system-NNN`.

Output: `AssessmentReport.migration_waves` (`MigrationWavePlan`: `waves[]` with `id`, `name`, `order`,
`description`, `count`, `systems[]` of `{system, reason, source_doc}`, plus `inventory_documents`,
`total_systems`, `default_wave`, `max_rows_per_wave`). It is `null` when the profile has the switch off. When
the switch is on but no inventory document exists, `inventory_documents` is empty, the report carries a
warning and the Markdown shows a one-line note instead of the section.

## Requested documents (`config/requested_documents.yaml`)

The list of documents a client is asked for (REC-08), 44 today, grouped by area. `readiness request-list
--profile <id>` (or `GET /profiles/<id>/requested-documents`) prints it as a checklist to send before the
assessment; every report then says, in section 2a, which of them the pack holds.

| Field | Meaning |
|---|---|
| `id` | `RD-<AREA>-<nn>`, stable |
| `title`, `area` | what the client is asked for, and the heading it is listed under |
| `domains` | scoring domains that need the document. A profile *expects* it when it scores at least one of them, so `security_only` asks for fewer documents than `default` |
| `contains` | one line on what it should hold; shown in the request list and next to every missing document |
| `match` | regular expressions, case-insensitive. Against the file name (folder and extension dropped, separators turned into spaces): **FOUND**. Otherwise against the first 400 characters of a document classified as one of `classes`: **LIKELY**. Otherwise **NOT FOUND** |
| `classes` | document classes such a document normally gets; they limit the LIKELY match |

Matching runs on the names as delivered, before redaction; the report shows the matched documents by whatever
name the run may show (the real name, a pseudonym from the engagement term list, or the opaque label of a
share-safe report). The checklist never changes a score: it is about what was delivered, the checks are about
what it says. To add a document, add an entry and run `make test` (a test checks that every entry is found by
a file named after its own title and that no pattern is loose enough to satisfy many entries at once).

## Redaction rules (`config/redaction.yaml`)

Top level: `version` and `rules` (list, applied in file order). Rule fields:

| Field | Type | Default | Meaning |
|---|---|---|---|
| `name` | string | required | Key in the redaction summary counts |
| `kind` | `secret`, `pii` or `identifier` | required | Decides the mode behaviour below |
| `pattern` | string | required | Python regular expression, compiled with `re.I` and `re.M` |
| `placeholder` | string | `name` | Text inside the replacement token |

Mode behaviour (`READINESS_REDACTION_MODE`):

| Mode | `secret` rules | `pii` and `identifier` rules |
|---|---|---|
| `off` | masked as `[REDACTED:<placeholder>]` | not applied |
| `mask` | masked | masked as `[REDACTED:<placeholder>]` |
| `pseudonymize` (default) | masked | replaced by `<placeholder-NN>`, numbered per placeholder in order of first appearance and stable for the run |

Redaction runs on every document before scoring, so signals, snippets, reports and any model prompt
see redacted text. In `pseudonymize` mode with `READINESS_PROVIDER=local`, the token-to-original mapping
is written to `pseudonym_mapping.local.json` in the run folder and nowhere else. Counts per rule appear in
the report's data-handling section.

**Engagement terms (GRD-13).** `READINESS_ENGAGEMENT_TERMS_FILE` (per run: `--terms-file`, `--term`; API
`engagement_terms`) names a YAML or text file of names only the operator can know: categories of literal
names plus an optional `patterns:` section of regular expressions per category. They are replaced after the
rules above, in every mode, in document text, document names and prompts; the category is the placeholder
(`organisation` gives `<org-NN>`, `people` `<person-NN>`, `sites` `<site-NN>`, `hosts`, `projects`, `brands`,
`vendors`; any other name is used as written). Counts appear as `term:<placeholder>`. The file is never part of
this repository. `suggest_stopwords` in `config/redaction.yaml` only trims the candidate list of
`readiness suggest-terms`; it has no effect on redaction. Procedure: `docs/runbooks/REDACTION_REVIEW.md`.

`READINESS_SHARE_SAFE=true` (per run: `readiness assess --share-safe`, API `share_safe=true`) overrides the
mode with `mask`, switches snippets off and replaces document names in the report with `doc-<hash>` labels;
see `docs/security/DATA_HANDLING_POLICY.md`, "Sharing a report outside the tenant".

## LLM pricing (`config/llm_pricing.yaml`)

Used only to estimate the cost shown in reports and audit events; it never affects scoring or egress.

| Field | Type | Meaning |
|---|---|---|
| `models.<model id>.input_per_million_usd` | number | List price per million input tokens |
| `models.<model id>.output_per_million_usd` | number | List price per million output tokens |
| `models.<model id>.currency` | string | Always `USD` for now |
| `models.<model id>.as_of` | date | When the price was last checked |

Estimate = `input_tokens * input_price / 1e6 + output_tokens * output_price / 1e6`, rounded to six decimals.
A model with no entry yields `estimated_cost_usd: null` rather than an error, so add entries as you adopt
models. Cached-input, batch and long-context tiers are not modelled; treat the figure as an upper bound at
list price.

## Evaluation packs and score drift

`tests/evals/packs/` holds 20 synthetic document packs, each with an `expected.yaml` that pins the composite
score, the composite coverage and every domain's score and coverage for the configuration as committed, in
rules-only mode and with the (mock) LLM judge. `tests/evals/test_evals.py` runs them as part of `make test`;
a value outside the pack's tolerance (1.0 point by default) or a changed designed check status fails CI.

Changing scoring configuration therefore has one extra step: run `make evals`; if the drift is what you
intended, run `make evals-refresh` and review the diff of the `expected.yaml` files like a snapshot. The
packs and the refresh workflow are documented in `tests/evals/packs/README.md`.

## OCR for scanned documents (environment settings)

Scanned PDFs and raster images (`.png`, `.jpg`, `.jpeg`, `.tif`, `.tiff`) are read with the `ocr` extra
(pypdfium2, pytesseract, Pillow) and the `tesseract-ocr` binary, both installed in the container image. OCR
runs inside the process with the local binary; no page image or text leaves the machine. These are
`READINESS_*` environment settings (`src/readiness/config.py`), not YAML:

| Setting | Default | Meaning |
|---|---|---|
| `READINESS_OCR_ENABLED` | `true` | `false` leaves scanned PDF pages empty and reports image files as unreadable (an extraction warning, never a failure) |
| `READINESS_OCR_MIN_CHARS_PER_PAGE` | `20` | A PDF page on which `pypdf` finds fewer characters is treated as scanned and OCR'd; text PDFs never touch OCR |
| `READINESS_OCR_MAX_PAGES` | `50` | OCR budget per document; pages or image frames beyond it are skipped and the document is marked `truncated` |
| `READINESS_OCR_DPI` | `200` | Render resolution for PDF pages before OCR |
| `READINESS_OCR_LANGUAGES` | `eng` | Tesseract language codes joined with `+` (`eng+deu`); each needs its `tesseract-ocr-<lang>` package |

When the extra or the binary is missing, a scanned document gets an extraction error that names the install
step (`install the ocr extra ... and the tesseract-ocr binary`), the text `pypdf` did find is kept, the run
continues and the report lists the document under warnings. The audit log records `ocr_pages` per document
(a count, never content).

## What is not configurable (requires a code change)

- the confidence values attached to rule verdicts (0.6, 0.7, 0.5, 0.3) and the evidence cap of eight hits
- the snippet window (80 characters) and the rule that decides whether a signal is a regex
- the document classifier's keywords, weights and threshold (`src/readiness/ingestion/classify.py`)
- the impact and effort weight tables, the 0.5 discovery factor, the six-question cap and the way merged
  actions combine priority (sum), effort and impact (maximum)
- the LLM judge prompt, the 2,000-character floor per selected document and the ranking rule for pre-selection
  (the document count and the character budget per call are environment settings, see *What the judge sees*)
- the composite being a weighted mean, the grade letters, and the report layout
- supported file types and extraction behaviour (`src/readiness/ingestion/extract.py`)
- runtime limits such as `READINESS_MAX_DOC_BYTES`, `READINESS_MAX_TEXT_CHARS` and the `READINESS_OCR_*` switches above, which are environment settings, not YAML
