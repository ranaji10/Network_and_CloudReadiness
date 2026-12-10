# Runbook: redaction review of a document pack (GRD-04, GRD-13)

No real model sees a client's text until this review is done for that client's pack and recorded. The rules in
`config/redaction.yaml` recognise shapes (IP addresses, e-mails, keys, FQDNs). They cannot know a client's own
names. The first rehearsal on the fictional 45-document pack left the organisation name in 642 places, 843
unqualified host names and 1,210 site codes. The engagement term list closes that gap, and this review is how
the list gets written.

Everything below runs locally with the mock model. Nothing is sent anywhere.

## 1. Draft the term list

```bash
PACK=/path/to/the/pack
uv run readiness suggest-terms "$PACK" > terms.draft.yaml      # reads the pack; prints candidates, writes nothing else
```

The draft is commented YAML: capitalised phrases, host-like tokens and code families that still appear after
redaction, with how often. Copy it next to the engagement's files (never into this repository) and:

- uncomment the names of the organisation, its brands and in-house systems, its people, its sites and its local
  suppliers, and move each under the category it belongs to (`organisation`, `brands`, `people`, `sites`,
  `vendors`, `hosts`, `projects`; the category becomes the placeholder, `<org-01>`, `<site-03>`);
- turn a family (`kdc1p-* (121 distinct)`) into one entry under `patterns:` rather than 121 lines;
- **leave technology products alone** (a firewall brand, a backup tool, a cloud service): they are the evidence
  the checks look for, and hiding them lowers the score for no privacy gain;
- delete the rest (headings, job titles, public bodies).

`tests/evals/realistic/aamar_mach/engagement_terms.yaml` is a complete worked example.

Rules of matching, so the list stays short:

| You write | It also hides | It does not touch |
|---|---|---|
| `Example Holdings` | `EXAMPLE HOLDINGS`, `example-holdings`, `Example_Holdings`, `ExampleHoldings`, and the name wrapped over a line break | `Example Holdingsworth` (never inside a longer word) |
| `EH` (three characters or fewer) | `EH-NET-001` | `eh`, `Eh`, `EHS` (short names match exactly as written) |
| `patterns: hosts: ['(?i)\bkdc1[a-z]?(?:-\n?[a-z0-9]+)+\b']` | every host of that family, including one that a PDF wrapped after a hyphen | anything the expression does not match |

Allow a line break after a hyphen in every pattern (`-\n?`): PDF extraction wraps long names there. The worked
example missed exactly that on its first run.

## 2. Iterate until nothing of theirs is left

```bash
uv run readiness suggest-terms "$PACK" --terms-file terms.yaml --min-count 1 --top 200
```

Matches of the list no longer show. Repeat until the remaining candidates are headings and technology. Then
read a sample the way a model would see it:

```bash
uv run readiness redact some-extracted-text.txt --terms-file terms.yaml | less
```

Check in particular: cover pages and footers (the organisation's legal name, registered address), approval
tables (people), diagrams' text layers (host names), spreadsheet owner columns, file names.

## 3. Run with the list

```bash
uv run readiness assess "$PACK" --terms-file terms.yaml                     # CLI
READINESS_ENGAGEMENT_TERMS_FILE=/secure/path/terms.yaml                     # a deployment serving one client
# API: "engagement_terms": ["Example Holdings", "EXH-DC1"] in the JSON body, or a repeated form field on the
# upload endpoints (never a query parameter). Literal names only; patterns come from the operator's file.
```

The report's data-handling section states how many terms were in force and the count of replacements per
category (`term:org=1710`), never the terms. Document names in the report and in prompts carry the pseudonym;
`pseudonym_mapping.local.json` (local runs only) maps them back for the analyst.

## 4. What the list cannot do

- It hides what is listed. A person named once in one document is not in the draft (`--min-count 1` shows
  them, at the price of a long list). Named-entity detection (GRD-05) is the complement, not a replacement.
- A document's `uri` and the run's `source_uri` are storage pointers and are kept as they are so a run can be
  repeated. They are never sent to a model. A report that leaves the tenant is rendered share-safe, which drops
  both.
- The chat agent takes no term list as a tool argument: names typed into a chat would reach the agent's own
  model. For the agent, set `READINESS_ENGAGEMENT_TERMS_FILE` on the deployment.

## 5. Record the review (before egress is enabled for that client)

Write `docs/decisions/ADR-<date>-redaction-signoff-<engagement-code>.md` with: the date, the reviewer, the
number of documents, the redaction counts from the report, the categories in the term list and their sizes
(never the terms), what was sampled by eye, and what remains unhidden on purpose. Use an engagement code, not
the client's name. Only then may `READINESS_ALLOW_LLM_EGRESS=true` be set for runs on that pack.
