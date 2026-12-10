# Configuration

Everything that decides *what* the tool measures and recommends lives here as YAML. Code decides *how*.
Full field reference: `docs/architecture/CONFIG_REFERENCE.md`.

| Folder / file | What it holds | Loaded by |
|---|---|---|
| `profiles/*.yaml` | Which domains count, their weights, grade thresholds, signal rules, provider preference | `readiness.scoring.profiles.load_profile` |
| `scoring/*.yaml` | One domain per file: pillars with weights, checks with points, signals and CCM control ids | `readiness.scoring.profiles.load_domain` |
| `recommendations/catalog.yaml` | One entry per check id: the action, effort, impact and GCP / AWS / open-source / process options | `readiness.recommend.engine.load_catalog` |
| `requested_documents.yaml` | The 44 documents a client is asked for, with the file-name patterns that recognise them; drives `readiness request-list` and section 2a of every report (REC-08) | `readiness.recommend.checklist.load_requested_documents` |
| `recommendations/waves.yaml` | Migration waves (quick wins, core, legacy): the signals that place an inventory row in a wave, the default wave and the per-wave row cap; used by profiles with `migration_waves: true` | `readiness.recommend.waves.load_wave_config` |
| `redaction.yaml` | Regex rules for secrets, PII and identifiers, applied before anything leaves the process | `readiness.guardrails.redaction.Redactor.from_config` |

The directory is found in this order: `READINESS_CONFIG_DIR`, then `<repo>/config`, then a `config/`
folder next to the installed package (Agent Runtime bundle), then the copy bundled into the wheel.

## Edit, test, repeat

```bash
uv run readiness profiles                      # list profiles and their domains
uv run readiness checks cloud_readiness        # list a domain's pillars, checks, points and CCM ids
uv run readiness controls "key rotation"       # search the CSA CCM v4.1 catalog for a control id
uv run readiness redact some.txt --mode mask   # see what the redaction rules do to a file
make test                                      # schema validation and invariants
make demo                                      # full offline run on the synthetic sample, with snippets
```

## Changing scoring configuration

Scores are pinned by an evaluation set of 20 synthetic document packs (`tests/evals/packs/`, part of
`make test`). After editing anything under `scoring/` or `profiles/`:

```bash
make evals            # runs just the packs; fails on drift beyond each pack's tolerance (1.0 point)
make evals-refresh    # if the change is intended: re-pin expected.yaml, then review `git diff tests/evals/packs`
```

Every number that moves in the diff should be explained by the change you made; commit the refreshed files with
the configuration change. `tests/evals/packs/README.md` describes each pack and how to widen a tolerance.

Tests enforce these invariants (`tests/test_config_profiles.py`):

- every profile and every domain parses against the pydantic schema (unknown fields are an error);
- check ids are unique within a domain;
- every check has `signals` or `strong_signals`;
- every `ccm` id exists in the CSA catalog;
- every check has an entry in `recommendations/catalog.yaml`;
- every pillar weight is greater than zero.

## Worked example: adding a check

Goal: score whether DNS filtering is in place, in the network security domain.

1. Pick the pillar and an id with the domain prefix (`NS-`, `CR-`, `AI-`). Append under `detection` in
   `scoring/network_security.yaml`:

   ```yaml
         - id: NS-DET-05
           title: DNS-layer filtering of malicious domains
           points: 3
           ccm: [I&S-09, TVM-02]
           signals: ["dns filtering", "protective dns", "cisco umbrella", "cloudflare gateway", "dns security", "sinkhole"]
           strong_signals: ["protective dns"]
           negative_signals: ["no dns filtering"]
           question: Is outbound DNS resolved through a filtering service that blocks known-bad domains?
   ```

2. Check the control ids exist: `uv run readiness controls I&S-09` and `uv run readiness controls TVM-02`.
3. Add the matching catalog entry in `recommendations/catalog.yaml`:

   ```yaml
     - check_id: NS-DET-05
       title: Route outbound DNS through a filtering resolver
       rationale: DNS is the cheapest place to break malware callbacks and phishing links.
       effort: S
       impact: medium
       options:
         - provider: gcp
           product: "Cloud DNS response policies + Cloud Armor / Cloud NGFW threat lists"
           note: "Fits every VPC that resolves through Cloud DNS. Wrong when clients resolve on-prem, where the filter belongs on that resolver."
           url: https://cloud.google.com/dns/docs
           cost_band: low
         - provider: aws
           product: "Route 53 Resolver DNS Firewall"
           note: "Fits any VPC count with one rule group per Organization. Wrong when resolution happens outside AWS."
           url: https://docs.aws.amazon.com/route53/
           cost_band: low
         - provider: oss
           product: "Pi-hole or Technitium with threat-intel block lists; Quad9 upstream"
           note: "Fits a single site or small branch network. Wrong when the client needs central policy across many sites."
           url: https://docs.pi-hole.net/
           cost_band: none
   ```

   Every `gcp`, `aws` and `oss` option needs a `url` (the product's official documentation page) and every
   option needs a `note` of at most 220 characters: a sizing hint, then a sentence starting with
   `Wrong when` that says when the option is the wrong choice. `process` options link to the most relevant
   public reference (CSA CCM / STAR, NIST, CIS, FinOps Framework); `url: null` is allowed only when the
   note says "no authoritative reference". Every option also needs a `cost_band` (`none`, `low`, `medium`
   or `high`): the indicative *incremental monthly run cost* for a mid-sized organisation (roughly 200 to
   2,000 staff), not the implementation effort and not a quote. `process` options are always `none`; the
   rule set for the other providers is in the catalog's header comment. Never write an exact price.
   `test_every_catalog_option_has_docs_link_and_limitation_note` enforces all of this.

4. Run `make test`, then `make demo` and confirm the new row appears with the status you expect. If the
   pillar's total points changed, nothing else needs editing: pillar maximums are computed.

## Writing signals

- **Word or regex?** A signal is treated as a regular expression when it contains any of `\ [ ] ( ) . * + ? |`;
  otherwise it is matched as a whole, case-insensitive word or phrase (`\bphrase\b`). A dot makes it a
  regex, so `10.0.0.0` matches `10a0b0c0` too; write `10\.0\.0\.0` or avoid dots.
- **Weak vs strong.** Each entry in `signals` found in a *home document* of the check (see below) counts as
  one distinct signal; `met_min_signals` distinct ones (default 2) make the check PASS, one makes it PARTIAL.
  A single `strong_signals` hit is PASS on its own, and so is a home document whose **title** names a signal
  (a file called "Utilisation Report" is about utilisation). Use strong signals only for phrases that can only
  mean the control is in place.
- **Negative signals** say the control is absent (`"no firewall"`, `"mfa is not enforced"`). With
  `rules.negative_overrides` true they make the check FAIL, unless there is enough evidence of the control
  *outside the statement that carries the negative* (other sentences, other rows, other home documents): then
  the negative is an exception to a control that exists and the check is PARTIAL
  (`rules.negative_with_evidence: partial`, the default; `not_met` restores "any negative means FAIL"). Keep
  them literal and rare; a loose negative such as `"not"` would fail everything.
- **Distinct means distinct strings.** The same signal found in five documents is still one signal. Spread
  synonyms across entries rather than repeating one.
- **Scoring runs on redacted text.** IPs, hostnames, e-mails and secrets have already been replaced by
  placeholders when signals are evaluated, so never write a signal that depends on them.
- **`doc_classes`: home documents.** The kinds of document that *describe* the control (`network`,
  `architecture`, `security_policy`, `compliance_audit`, `inventory`, `data_storage`, `identity`,
  `backup_dr`, `contract_license`, `ai_ml`, `operations`). Set it on the pillar; a check may override it. A
  document counts when its primary class or one of its secondary classes is listed (the classifier gives a
  consolidated "IT overview" several classes). The same words in any other document are a **mention**: a VPN
  product in a licence sheet says a licence was bought, not that remote access is secure. What a mention is
  worth is a profile rule:
  - `rules.outside_home_docs` (default `no_evidence`): the pack has home documents for the check, but the
    signals are only elsewhere. The check stays NO EVIDENCE and becomes a discovery question; the mentions are
    still listed. `partial` and `full` are the looser settings.
  - `rules.without_home_docs` (default `partial`): the pack has no home document for the check at all (a
    start-up with one technical note). The mention is then the only evidence there is and counts as weak
    evidence, PARTIAL at most.
  Stored questionnaire answers (class `questionnaire`, written by `readiness answer` and scored with
  `--include-answers`) are home evidence for every check; only the answer text is scored, never the quoted
  questions or check titles.
- **`asks_for: control | artefact`.** Most checks ask whether something *operates* (`control`, the default).
  Some ask whether a register or inventory *exists* (`artefact`: a server inventory, a data classification
  register, a cost baseline). The difference matters for stated weaknesses, next.
- **Stated weaknesses (`gap_language.yaml`).** When a home document says, in the same sentence or table row
  as a signal, that something is overdue, not yet done, excepted or not working, the check is held at PARTIAL
  instead of PASS and the statement is listed in section 3a of the report (the configured phrase always, the
  text only when snippets are on). `rules.stated_gap_min_hits` (default 1; 0 = off) sets how many are needed.
  An `artefact` check is not lowered: the end-of-life servers an inventory lists are its content, not a
  defect of the inventory; they are still listed. Phrases follow the signal convention. Keep them specific:
  a word that is common in healthy documents ("planned", "exception", "finding") marks everything as weak.
  Measure a change with `make eval-realistic` (`tests/evals/realistic/README.md`).
- **`question`** is only used when the LLM judge is enabled (`READINESS_USE_LLM_JUDGE=true`); it is the
  question put to the model for that check. `tags` is free-form and unused by the engine.

## Profiles

Copy `profiles/default.yaml`, change `id`, domain weights, `thresholds`, `rules` and `target_providers`.
New profiles are discovered automatically and selected with `--profile <id>` or the `profile` query
parameter of the API. Domain weights are relative; they do not need to sum to 100. Set
`migration_waves: true` (as `gcp_migration.yaml` does) to add the migration-wave section to the report.

## Migration waves

`recommendations/waves.yaml` sorts the systems listed in documents classified `inventory` (as primary or
secondary class) into waves (`quick_wins`, `core`, `legacy`). Only **tables of systems** are read: a header row
with a cell from `system_columns` (hostname, server, vm, ...) and one from `table_hints` (os, vcpu, site, ...),
then one system per row, labelled by that column. Prose, summaries and tables without a system column are
ignored; when no table has a system column, tables with an `application_columns` header are used instead, and
a system that appears in several documents is counted once. Each wave has `signals` written like check
signals; waves are tested from the highest `order` down and the first match wins, so a legacy signal beats a
core one. Rows matching nothing go to `default_wave` (`core`: an unknown workload needs an assessment before
it is called a quick win). `max_rows_per_wave` caps the rows printed per wave (the count stays complete).
Planning runs on redacted text, so fully qualified host names appear as pseudonyms such as `<host-01>`; a
share-safe report shows `system-NNN` instead of any label. The reason column is the configured signal, never
document text.
Try it with `uv run readiness assess tests/fixtures/synthetic_acme --profile gcp_migration`.

`rules.dedupe_by_product` (default `true`) merges actions whose preferred option (first after the
`target_providers` ordering) shares a product family: one action per family, priority summed, with a
`Closes:` line naming every check it closes. Tag the options in `recommendations/catalog.yaml` with
`family: <tag>` to declare a family; untagged options only merge when their product text is identical.
Set the rule to `false` to get one action per check.

`rules.max_cost_band` (unset by default) drops catalog options whose indicative monthly `cost_band` is
above the given one (`none` < `low` < `medium` < `high`) before the preferred option is chosen. An action
whose options are all above the ceiling is kept with no options and the sentence "No option within the
cost ceiling" in its rationale, so the finding stays visible. `public_sector` sets it to `medium`. The
report prints the band after each product (`· cost: low`) and a legend under the actions heading.

A profile may also carry `pillar_weight_overrides: {domain_id: {pillar_id: weight}}` to stress some
pillars of a domain without editing `scoring/<domain>.yaml`. Pillars not listed keep their configured
weight; an unknown domain or pillar id, or a weight of zero or less, fails at load time. The overrides are
applied once, in `load_domains`, so scores, recommendation priorities and the report all use them.

Shipped profiles:

| Profile | Emphasis | When to use |
|---|---|---|
| `default` | Balanced security / cloud / agentic AI (40 / 35 / 25) | First look at any organisation |
| `gcp_migration` | Cloud readiness dominates (50 / 35 / 15), GCP products listed first | A migration roadmap engagement |
| `security_only` | Network security only | A pure posture review, no cloud or AI scope |
| `healthcare` | HIPAA / HITRUST style data protection: identity, audit logging, encryption, recoverability; security 45 / cloud 30 / AI 25; grade A at 90, evidence gate 80 | Providers, payers, life sciences, anyone handling PHI |
| `finance` | PCI DSS / SOX style controls: segmentation, tamper-evident logging, change control, resilience; security 45 / cloud 35 / AI 20; three signals for a PASS, grade A at 90, evidence gate 80, 50 recommendations | Banks, payments, insurers, anyone in an audited control environment |
| `public_sector` | FedRAMP style baselines, data sovereignty and residency, transparent AI governance; cloud 45 / security 35 / AI 20; open-source options before AWS; evidence gate 75 | Government, education, public bodies with residency or procurement constraints |

Industry profiles raise `high_confidence_coverage` and the grade thresholds where the sector expects
stronger evidence; they never change which checks exist or how signals are matched.

## Redaction rules

Rules in `redaction.yaml` run in file order with the `re.I | re.M` flags. `kind: secret` rules are
always masked irreversibly, in every mode. `pii` and `identifier` rules are masked in `mask` mode and
replaced by stable per-run pseudonyms (`<ip-01>`, `<host-02>`) in `pseudonymize` mode. Put specific
patterns before general ones, and test each new rule with `uv run readiness redact` plus a case in
`tests/test_redaction.py`.
