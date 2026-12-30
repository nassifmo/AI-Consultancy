# Preparing company extracts

Use a mapping profile to convert local CSV, JSON or JSONL exports into the evaluator's existing file format. The adapter reads the named files, converts explicitly mapped fields and records source hashes and row references. It can preview the conversion without saving or publish a reproducible bundle.

## Review and approve the data

In Streamlit, open **Prepare company files**. Select a profile and a source ZIP
or select the individual CSV, JSON and JSONL files. **Evaluator exports ZIP**
previews files that already use our format. **Preview synthetic company extract**
exercises the same workflow using shipment case S32.

1. **Files received** lists mapped, withheld, duplicate and conflicting records,
   the study period and the evidence cutoff.
2. **Mapping preview** lets you compare an original record with its mapped
   values and trace the output back to the source.
3. **Review issues** shows searchable checks and a downloadable issue register.
   For a missing source path, review a proposed mapping or edit the profile
   manually. Previewing a trial leaves the current draft in place. Applying a
   trial requires a reviewer note and reruns the input checks. Optional Ollama
   suggestions use field paths and schema details on this computer. Values from
   customer records stay in the local review.
4. **Approval** records a reviewer and the unresolved evidence. **Approve for
   evaluation** publishes one reviewed copy and selects it for **Run evaluation**.
   A study period, evidence cutoff and identifiable enquiry are required.

The review opens with **What this data can and cannot show** (`data_statement` in the
`inspect-exports` JSON and in the evaluation result): the data level reached, each result
with what holds it back, and three questions for the company. The answers go in `metadata`:

| Question | Where the answer goes |
|---|---|
| When could staff or the AI see each tracking update? | `tracking_creation_visibility_ref`, or `event_available_datetime` on each update |
| Which files are complete? | `source_completeness`: `complete` or `partial` for each file |
| Which accounts are AI and which are people? | `sender_accounts`, for example `{"support-bot": "ai_agent", "agent-12": "human"}` |

`sender_accounts` fills in senders that the files leave unknown. If a file says the
opposite, the sender becomes unknown and the difference is reported.

Before approval, **Evidence for each measurement** (also in `inspect-exports` JSON
under `measurements`) shows, for response speed, answer accuracy and relevance, case
handling, human work, assigned comparison, costs and company QA: the population and
its basis, usable and unknown records, coverage, affected record IDs and the reasons.
Each record counts once per measurement. Coverage is blank when the population is
empty, and a breakdown by valid recorded assignment is shown where allocation exists.
The **Review issues** and **Approval** tabs show the same checks, and a new approval
records them with its limitations. These are preliminary checks. A missing reply text
limits accuracy without removing a valid response timestamp. An event first published
after a reply cannot support the check for that reply.

### Approval records and source audit

Approvals are written as **version 2** records in `exports/intake_approval.json`. The
record holds the reviewer, note, decisions, limitations, measurement checks, the
SHA-256 fingerprint and size of every export file, and a **lineage**:

| Lineage | Meaning |
| --- | --- |
| `prepared_source` | Mapped from company files. The approval binds an audit manifest of the exact source files, mapping profile and preparation record. The preparation record binds the source digests to the normalized export digests. |
| `normalized_extract` | A standardized extract was supplied directly. The normalized extract is the source of record. |
| `legacy_unverified` | A version 1 approval. Export fingerprints are still checked; raw source lineage is unverified. |

For prepared sources the approved bundle is `approved-<id>/exports/` plus a sibling
`approved-<id>/audit/` holding `raw/`, `profile.json`, `preparation.json` and
`audit_manifest.json`. Keep the `source_audit_required` marker when moving a full
bundle so a missing `audit/` can be detected after relocation. Approval re-checks the
reviewed fingerprints of the exports, sources, profile and preparation and refuses if any
changed since the preview. The bundle is published atomically.

Reopen an approval with **Reopen and audit** in Streamlit or:

```powershell
.venv/Scripts/python.exe -m pilot audit --source <approved-exports>
```

A changed approved export fails in every mode. The source audit reports `verified`,
`failed` (an audit file changed, is missing or was added; the command exits 1),
`unavailable` (an exports-only copy of a prepared approval), `not_applicable`
(normalized extract) or `legacy_unverified`. Streamlit checks saved approvals when
selected and when a run starts. The evaluator CLI checks the approval before a run.
After an audit failure, restore the reviewed inputs or prepare and approve a new
revision. To use a detached copy, copy only `exports/` under a new parent directory.
The evaluation engine reads only `exports/`. A direct Python analysis can
accept an audit performed at intake as `intake_audit`, otherwise it records the prepared
source as `not_checked`. Run provenance includes `intake_audit` and `intake_lineage`.
Raw files and mappings stay out of run bundles, downloads and Git.

The command line can review and approve exports from a prepared bundle or from
an existing standardized extract:

```powershell
.venv/Scripts/python.exe -m pilot inspect-exports --source <draft-exports>
.venv/Scripts/python.exe -m pilot approve --source <draft-exports> --output pilot_imports --reviewer "Reviewer name" --note "Review evidence and outstanding limitations"
.venv/Scripts/python.exe -m evaluator --exports <approved-exports> --analyze
```

Reviewed company exports and intentionally synthetic benchmark exports are
supported. Company exports need source coverage declarations for conclusions
that depend on complete histories.

## Tracking history available at reply time

Map `tracking_events.event_available_datetime` to the first time the specific
support channel could retrieve the event. Preserve its creation and occurrence
timestamps separately. A clearly identified source-owner confirmation can
support creation-time fallback through `metadata.tracking_creation_visibility_ref`.
An explicit availability time takes precedence. If the evidence cannot
establish when a relevant revision was available, the affected historical
check remains unknown. Reviewed synthetic benchmarks can use their recorded
creation times.

```python
from pilot import import_source

preview = import_source(source_directory, profile)
prepared = import_source(source_directory, profile, output_directory)
draft_exports = prepared["exports_path"]
```

## Files in an unknown format

Without a mapping profile, let the tool find a first one. In the app, open **No mapping profile yet** under
**Company files and mapping**. On the command line:

```powershell
.venv/Scripts/python.exe -m pilot propose --source <company files> --output pilot_imports/draft.json --ollama-model qwen2.5:7b-instruct --timezone Asia/Beirut --day-first yes
```

1. **Code measures each column:** unique values, times, numbers, sentences, and whether its values are another file's IDs.
2. **Names come first.** Known names are matched without AI, so `--ollama-model` is optional.
3. **The local AI chooses only among columns that fit.** It is asked in two ways, and only equal answers count. It receives column names, the kind of values and short repeated values.
4. **Code checks the result:** IDs are unique, times are readable, links between files hold, and replies come after their request.
5. **A person decides the rest.** The draft lists its open questions. Write each answer in the draft (or in the app), correct the mapping where needed, then import and approve. Approval is refused while a question has no answer.

If a file or column is not recognised, say what it holds and run the command again with a new output name:
`--table tickets.csv=enquiries --column tickets.csv:Created=received_at`.

The tool never guesses who is an AI, a missing time zone, or whether 03/04 is March or April. A company word that
nobody can place becomes unknown. Excel files must be saved as CSV first. For Salesforce files use `python -m pilot.salesforce`;
its first lines list the optional files for groups, AI runs, working time and bills.
The columns of a controlled comparison, such as `assigned_arm`, are not proposed; add them to the profile by hand.

## Mapping profile

A time column can have a `timezone` and a `format` such as `%d/%m/%Y %H:%M`. A CSV table can have a `delimiter`.


The profile has `schema_version` of `1.0`, a `profile_id` and `profile_version`, explicit `metadata`, and `tables`. Metadata needs the study start and end and the data cutoff as ISO times with UTC offsets. A source owner should confirm what period the export covers and whether each table is complete, partial, or unknown. The adapter defaults those declarations to unknown.

```json
{
  "schema_version": "1.0",
  "profile_id": "partner-sample",
  "profile_version": "1",
  "metadata": {
    "dataset_origin": "unconfirmed",
    "study_period": ["2026-11-01T00:00:00+00:00", "2026-11-08T00:00:00+00:00"],
    "data_cutoff": "2026-11-15T00:00:00+00:00",
    "source_completeness": {"enquiries": "partial"}
  },
  "tables": {
    "enquiries": {
      "file": "tickets.csv",
      "format": "csv",
      "columns": {
        "enquiry_id": "ticket_id",
        "customer_id": "account_id",
        "received_at": {"path": "created", "type": "datetime", "timezone": "Asia/Beirut"},
        "enquiry_type": {"path": "category", "values": {"Tracking": "status", "Delay": "delay"}},
        "customer_message": "description"
      }
    }
  }
}
```

Supply one mapping per canonical table. The available tables are the names in `evaluator/exports.py`. Each table identifies a direct filename and `csv`, `json`, or `jsonl` format. JSON may specify a `records_path` such as `data.records`. Column paths may identify a direct field or a nested path such as `ticket.account.id`. A direct key takes precedence over interpreting dots as nesting.

Mappings support `string`, `datetime`, `integer`, `number`, `boolean`, `list`, and `object_list`. An `object_list` may have `items` mappings to convert each nested record, as in the agent-tool trace example. A `values` object explicitly maps enums or source booleans. Unknown mappings, invalid types and ambiguous local times are reported. A missing field remains unavailable. JSON and JSONL bodies must contain records. Structured content remains data and is never evaluated as instructions or code.

### Normalization shared by intake, preview and the evaluator

- **Container lists** may arrive as a JSON array, a historical JSON-array string or a
  semicolon-separated string. One parser handles all three, writes canonical
  semicolon-separated IDs to mapped CSV, keeps valid members and reports invalid ones
  (`invalid_container_member`). An incomplete list never supports the single-container
  inference, and every container lookup still checks shipment ownership.
- **Coverage declarations** in `source_completeness` may be keyed by table name or export
  filename. Identical declarations agree. Conflicting values make that source unknown and
  appear in the review register; invalid values and unrecognized keys cannot establish
  completeness. Synthetic benchmarks without declarations keep their historical fallback.
- **CSV files** use one bounded reader for mapping, preview and loading: 100 MiB per file,
  250,000 records, quoted multiline fields of any size within the file limit. Rows with the
  wrong number of fields stay visible in the issue register; broken quoting or exceeded
  limits quarantine the file because row boundaries are no longer reliable.

### Company invoices

`ai_invoice.csv` accepts monthly aggregates (one row per period, charge and currency) or
company line items identified by `billing_account_id`, `invoice_id` and `invoice_line_id`.
Exact copies of a line count once; distinct lines are kept even when their amounts match;
conflicting versions of one line leave that billing group unverified. Each line must
reconcile units × rate to its amount. Company costs (`dataset_origin: company`) and any
line-item invoice need a reviewed `ai_invoice_reconciliation.csv` with `period`,
`line_item`, `currency`, `expected_amount`, `approved_by` and `source_ref`; the group's
decimal total must match the approved control total to the cent. A reconciled
single-rate group feeds the cost ledger. Groups with several rates, credits or currencies
keep a documented subtotal with their line IDs and are never treated as a complete cost.
The ledger output lists `invoice_groups` with their grain, status and reasons.

An optional `objects.cost_parameters` entry with a direct JSON `file` supplies the finance configuration object. Its field interpretation remains the cost ledger's responsibility. Missing finance files allow service evidence to be inspected. Missing allocation records and active-work measurements do not acquire inferred replacements.

## Prepared bundle

Publishing creates `import-<content digest>/` with `exports/`, `raw/`, `profile.json` and `preparation.json`. The preparation record includes the importer source hash, profile version, source file hashes and sizes, input/output row counts, conversion issues, duplicates, conflicting IDs and row provenance. Exact and conflicting duplicate records are retained for the evaluator's existing conflict handling. Malformed source rows are identified by their original record index and remain in the retained raw file.

The import directory is published atomically. Repeating the same conversion reuses the verified bundle, and a changed file or mapping creates a different ID. A bundle whose contents have been changed is rejected. The evaluator receives only `exports/`. Source data and mapping evidence stay outside that directory.

The preparation limits are 100 MiB per source file, 300 MiB total input and 250,000 records per table. These are implementation limits for this local release. Source files must be directly inside the selected source directory. Nested paths and symbolic links are rejected. An authenticated API or scheduled extraction would provide these local snapshots through a company-specific connector once access and the source contract are agreed.

The [renamed shipment example](examples/renamed_shipment/README.md) provides a mixed-format synthetic walkthrough. It preserves the evidence from S32 while illustrating the adjustment needed when a partner uses different field names.
