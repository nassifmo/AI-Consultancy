# Shipment evaluator meeting release verification

## Fixes from Bahaa's review of 69b806e, 2 December 2026

Bahaa's Windows run of `69b806e` gave 680 passed, 12 failed and 4 errors. We fixed each gap he
listed and added a regression test for each.

- **Windows demo.** Fixture writers in `datagen/` and `qa/` write `\n` line endings, and
  `.gitattributes` stops Git converting fixture bytes. `tests/test_fixture_bytes.py` rejects a
  new text write without an explicit newline. *Not yet verified on Windows:* Bahaa should
  regenerate the datasets after pulling and rerun the suite.
- **Intake, reader and KPI (sections 1–3).** The preview keeps enquiries whose required case never
  opened. A reply over 6,000 characters is read up to a sentence or clause boundary, and only
  claims inside the read part count. KPI exports list numerator, assessable-denominator and
  unknown IDs separately. Uploads accept `company_qa.csv` and `ai_invoice_reconciliation.csv`.
- **Comparison (section 4).** The older comparison table and HTML summary use the validated pair
  record. A roster with allocations outside the enrolment window, missing allocations or an
  implausible run of empty days blocks the comparison.
- **Finance (section 5).** Differences are read by policy name. Handling, downstream and capacity
  use only the comparison's enquiries and the declared period. A reversal must match the
  original's payer, currency and enquiries and cannot exceed it. The standalone finance command
  drops repeated invoice lines.
- **Decision (section 6).** The decision engine uses only the comparison's enquiries; adding
  600 clean enquiries outside a comparison with 20 critical failures in 200 no longer proposes
  expansion. Critical failures count at any reply. The older suggested-action panel now lists
  failure evidence only. Finance and decision state are keyed by run, and the decision form takes
  safety approval, downside, value and incident evidence.
- **Observed.** **729 tests and 233 subtests passed** on Linux, Python 3.11.18. The clean demo
  package, pilot rehearsal, dictionary check and a nine-step browser walkthrough (intake, blocked
  mismatch, timeline, finance, save, new revision, review, download, costs) passed with no
  exceptions.
- **Demo change.** With a January-only horizon, 18 February follow-up handling entries in the
  clean demo are now excluded and listed, so that package's handling difference changes.

## Merge of the attribution, finance and decision work with the 2 December closeout

Merged Bahaa's `472b484` with the attribution, finance and decision commits (`eb62d7d`). Conflicts
were limited to imports in `app.py`, a renamed invoice-control flag in `evaluator/economics.py`,
the loader in `evaluator/exports.py` (both additions kept) and this report.

- **Reviewed fixtures.** The generator now writes `allocations.csv` and `experiment_manifest.json`
  for randomized designs, so the tiny, demo, dev, damaged and null-effect exports have new
  fingerprints. Regenerating them reproduces identical bytes. Their new fingerprints, and that of
  the `qa.allocation_mismatch` fixture, were added to `evaluator/synthetic_fixtures.json`; all
  existing entries are unchanged.
- **Hosted decision assistance.** The reply readers now accept only reviewed reply text. Decision
  assistance sends an allowlisted summary instead, so it now requires an analysis of reviewed
  synthetic fixture bytes (`data_readiness.reviewed_synthetic_fixture`) and authorizes only that
  exact summary message. Reply reading keeps the stricter check.
- **Observed.** **696 tests and 198 subtests passed** on Linux, Python 3.11.18. The clean demo
  package, pilot rehearsals and dictionary check passed.

## First implementation plan closeout, 2 December 2026

The starting point was `17399c0`, the existing default branch with Mohamad's intake,
verification, KPI and provider release. All evaluation and rehearsal data below is synthetic.
The full suite passed **588 tests and 198 subtests on Windows** and **588 tests and
198 subtests on Ubuntu**. Ubuntu used Python 3.11.18 with fresh scenario and demo exports.

| Original requirement | Evidence and observed result |
| --- | --- |
| Intake coverage before approval | Valid sent timestamps still support timing when text is missing. Later-published tracking cannot support the earlier answer. Review Issues, Approval and the CLI show the same count basis, unknowns, reasons and affected records, with per-arm coverage. `tests/test_intake_evidence.py` exercises raw examples. |
| Reopen and verify the original intake | The full mapped bundle is rechecked in Streamlit and the CLI. Tests independently change the raw export, mapping, preparation, approval or normalized exports and distinguish the full bundle from detached, normalized-only and legacy inputs. LF and CRLF versions of the 140,000-character transcript passed on Windows. |
| Verify the original sent reply and the actor | Clarifications and intermediate replies retain their material findings. Tests check quoted actors, wrong container, promised versus completed action, follow-up relevance and the exact deadlines. A later human correction leaves the AI failure visible. |
| Keep metrics traceable to the right evidence | Tests check shipment-scoped repeats and checkpoint coverage, the earliest verified useful answer, and QA matching by exact reply and rubric. A hand-counted case checks 75% assessable accuracy, 60% verified correctness and 60–80% missing-evidence bounds. Streamlit exposes the enquiries behind each measure. |
| Prepare and test both hosted reply readers | All 12 credential-free preflights passed across six reviewed fixtures and two providers. Mock tests cover provider response shape, grounding, usage, errors and budget. Only approved synthetic fixture bytes qualify for hosted tests. |
| Prepare and test both agent replay adapters | The scripted rehearsal recorded 10 trials and 5 pairs, with zero provider calls. The paired R01/R02 preflight scheduled four trials with at most 16 calls. Agent actions in this test use the synthetic world. |
| Verify the normal app and the exports | In the browser, a synthetic intake was previewed, approved, reopened, evaluated and traced to the corrected enquiry. Download controls were generated. The separate ZIP check reproduced folder analysis and verified every saved output hash. |
| Run compatibility and pilot rehearsals | Dictionary check passed. The scenario library contains 56 scenarios and 61 enquiry results. Four synthetic pilot rehearsals passed, and all six bulk datasets loaded. Historical scoring judgments are reported under their own policies. |

The six bulk datasets retained the preceding release's contact and eligible-root counts.
Before/after and regional staged rollout retained `unsupported_design` for attribution.
The clean demo retained full cost coverage across the three handling groups. The revised evidence
rules yield an illustrative baseline-to-v1 break-even of USD 9.75 per additional verified
one-hour resolution and USD 22.49 per additional verified resolution in that demo.

| Live requirement | Observed status |
| --- | --- |
| OpenAI reply reader | Preflight passed. Live run pending an authorized key and the two reviewers' case labels. |
| Anthropic reply reader | Preflight passed. Live run pending an authorized key and the two reviewers' case labels. |
| Paired OpenAI and Anthropic agent replay | Preflight passed. Live run pending authorized keys. |
| Carrier pilot | Carrier mappings, data access, measurement rules and comparison design still need validation with an authorized partner. |

Use the [paired smoke instructions](docs/REPLAY_QUICKSTART.md#paired-reply-reader-smoke) to
repeat the provider checks and capture first authorized results.

## Evidence drill-down completion, 30 November 2026

Closes the Streamlit gaps left after the 29 November release. Same environment and policy.

| Check | Observed result |
| --- | --- |
| Full suite | **669 tests and 192 subtests passed**, all offline. |
| New app paths (AppTest) | Downstream records (synthetic fixture) give a reconciled downstream view and reach **Costs and settings** (5 items; filters include payer, provider and model) and **Enquiry evidence** (linked cost and expense evidence). A changed assumption creates finance revision 2 and a new decision; the history lists the older version as superseded and the new one as draft. A formal company approval reference is recorded as an event. |
| Failed allocation check | `python -m qa.allocation_mismatch` (declared 0.90/0.05/0.05 against the demo roster) blocks every pair with `allocation_mismatch`; the test also builds it in a temporary folder. |
| Sensitivity | Break-even under the point estimate, interval limits and unknown-outcome limits; a $4 premium with a 0.1 gain gives $40, a 0.05 lower limit gives $80, and a negative lower bound gives no finite threshold. |
| Clean demo package and dictionary | The ZIP import reproduced the folder analysis and bundle hashes verified; `dictionary_tools check` passed. |
| Browser journey | Chromium against a local Streamlit server: intake preview and approval view → allocation-mismatch run shows the blocked comparison → clean demo, enquiry timeline → finance package with downstream records (reconciled) → assess and save (draft) → change a value assumption → revision 2 and a second decision version → record an attribution review (approved) → download the HTML review (contains the action and approved state) → Costs view shows the downstream trail. No exceptions or page errors. |

**Not covered in the browser.** The intake approval itself was not submitted in the browser run
(Streamlit tests cover approve, reopen and audit). A decision-ready expansion was not reached on
the demo, because the safety gap and modeled handling costs keep the action at "collect
evidence"; the service-owner terms form appears only for an expansion. Live hosted assistance
remains pending an authorized key and billable approval.

## Attribution, financial assessment and decision review, 29 November 2026

Executed on Linux with Python 3.11.18 from `requirements-lock.txt`, after regenerating the
scenario library, the `release_1` demo and the six bulk datasets (randomized designs now ship
`experiment_manifest.json` and `allocations.csv`). Adding `safety_confidence` to the analysis
configuration changes run IDs.

| Check | Observed result |
| --- | --- |
| Full suite | **665 tests and 192 subtests passed** (562 before this release), all offline. |
| End-to-end pipeline | Demo analysis → run bundle → comparison record → finance package → decision → review store: the package binds to the comparison ID, the decision ID is stable, it never authorizes a deployment change, and the time target stays an integer number of seconds. |
| Comparison records | Demo, tiny, dev, damaged and null-effect pairs are decision grade; confounded (before/after) and staged pairs are descriptive. Safety status is `gap` on all of them because repeated customers make enquiries dependent, so the exact one-sided bound is not reported. |
| Memory | Peak process memory on the largest extracts was 639–692 MiB with the bootstrap working arrays capped at 64 MiB; the batched bootstrap gives identical numbers. |
| Dictionary and fixtures | `dictionary_tools check` passed. |
| Pilot rehearsals | `qa.pilot_readiness` passed. |
| Clean demo package | The ZIP import reproduced the folder analysis and the bundle hashes verified (after allowing `allocations.csv` and `experiment_manifest.json` in exports ZIPs). |
| Bulk compatibility | Same contact, eligible-root and input-issue counts and the same design status as the previous release for tiny, dev, damaged, null-effect, confounded and staged. |
| Scripted replay | 10 of 10 trials recorded, 0 provider calls. |
| Streamlit (AppTest) | Comparison view shows the validated record; browsing views writes nothing; Recalculate scenario writes one finance package; Assess decision writes nothing; filtering gates writes nothing; Save, then an attribution approval with an evidence reference, moves the review state from draft to approved; the AI assistance button stays disabled until opted in. |
| Browser journey | Chromium against a local Streamlit server: run the demo, Comparison, Recalculate scenario, Assess decision (collect evidence), Save for review (draft); no exceptions or page errors. |

**Demo outcome (human baseline vs agent v1).** Decision grade; verified-resolution difference
+8.2 points (95% customer-cluster bootstrap interval 1.9 to 14.6 points). Handling cost is
modeled, downstream cost is not assessed, and the financial effect is therefore unsupported. With
synthetic limits and no approved safety confidence, the suggested action is to collect evidence;
the open gates are service requirements, safety in both arms, finance review, downside and
economic direction.

**Pending.** Live hosted decision assistance (needs an authorized key and billable approval),
a company-reviewed finance package with reconciled downstream records, and real reviewer
sign-off on company data.

## Intake, verification, KPI and hosted-provider release, 29 November 2026

Executed on Linux with Python 3.11.18 from `requirements-lock.txt`, after
`python -m datagen.scenario_library --write` and building the `release_1` demo. Policy
`0.9.0-proposed` (unchanged version; `verification.reference_patterns` added, empty by default).

| Check | Observed result |
| --- | --- |
| Baseline before changes | 387 tests and 135 subtests passed (commit `3fc8e89`). |
| Full suite after changes | **562 tests and 192 subtests passed**, all offline. |
| Dictionary and fixtures | `dictionary_tools check` passed. 56 scenarios, 61 expected enquiry results. |
| Pilot rehearsals | All four synthetic intake rehearsals passed with no mismatches; approval records matched run provenance. |
| Clean demo package | The ZIP import reproduced the folder analysis and the run bundle hashes verified. |
| Bulk compatibility | Tiny, dev, damaged, null-effect, confounded and staged produced the same contact, eligible-root and input-issue counts as the previous release (49/32/0, 9,154/6,960/2, 9,154/6,960/11, 9,255/6,960/1, 9,767/7,316/1, 9,228/6,960/1) and the same design status. |
| Scripted replay | 10 of 10 trials recorded, 0 provider calls. |
| Browser journey | Chromium against a local Streamlit server: clean demo evaluation, all six result tabs including **Operations and QA**, and the intake approval view with **Evidence for each measurement**; no exceptions. Streamlit tests additionally cover approve, reopen and audit (verified, then failed after a raw-file change) and evaluation on the approved files. |

**Intake.** Tests cover container lists as mapped arrays, JSON-array strings and semicolon
strings, invalid members and the wrong owner; completeness aliases and conflicts; a
140,000-character multiline reply between short rows through mapping, preview and loading;
two distinct $100 invoice lines totalling $200, duplicate copies of one line counted once,
conflicting versions and unreconciled groups; 20 blank replies out of 100 reported for
accuracy while timing stays at 100% coverage; stale previews and changes to raw files,
profile, preparation, exports and reviewer records; full-bundle relocation; legacy,
normalized-only and detached approvals; the `pilot audit` CLI; and evaluator file access
limited to `exports/`.

**Verification and KPIs.** Tests cover full and cropped quotes with correct and wrong
actors, passive wording, several actors, negation, promises, wrong and ambiguous case IDs,
complete and partial routing, the S28 unknown booking and pickup timestamp, a reader stub
labelling a courtesy as an action or status, a false intermediate routing claim before a
correct final reply, S33 courtesy follow-up, S2 missed follow-up after deletion, the exact
deadline, still due and incomplete logs; the S28 wrong-intent continuation, valid nested
repeat, new request, ambiguous link and later human correction; an unassigned resolved
enquiry shown descriptively but never compared; 6 correct, 2 incorrect and 2 unknown giving
75% assessable accuracy, 60% verified accuracy and 60%-80% bounds; timestamp ties, missing
and late replies, percentiles, S30's cutoff failure, missing work and zero denominators; and
company QA agreement, disagreement, duplicates, missing IDs, unmatched versions and sampled
coverage. One intentional change: S3 now reports a **missed** escalation deadline where it
previously reported unknown; its outcome is unchanged.

**Provider tests.** Both hosted readers and the Anthropic replay adapter were tested with
mocked transports only (success, refusal, malformed output, unsupported quote, timeout, rate
limit, missing credentials, metering, exhausted budget, company input rejected before network;
replay with several tool calls, wrong IDs, invalid arguments and cap exhaustion). The request
shapes follow the providers' published structured-output and tool-use documentation as
found through search; the full pages could not be fetched in this environment.

| Live test | Status |
| --- | --- |
| OpenAI reader (`gpt-6-luna`) | Pending: no key or billable authorization in this environment. Preflight verified. |
| Anthropic reader (`claude-haiku-5-5`) | Pending, same reason. |
| Paired replay R01/R02, OpenAI and Anthropic | Pending, same reason. Preflight: 4 trials, at most 16 calls, worst case $0.0256. |

Commands for an authorized run:

```powershell
.venv/Scripts/python.exe -m evaluator --exports datagen/datasets/scenarios/S28/exports --claim-provider openai --allow-billable-claim-reads --max-claim-reads 5
.venv/Scripts/python.exe -m evaluator --exports datagen/datasets/scenarios/S28/exports --claim-provider anthropic --allow-billable-claim-reads --max-claim-reads 5
.venv/Scripts/python.exe -m replay --live --model-spec openai:gpt-6-luna --model-spec anthropic:claude-haiku-5-5 --case-id R01 --case-id R02 --output runs/replay-paired-smoke-01
```

Confirm model availability on the account and the dated rate cards before relying on the
spend estimates. Carrier field meanings, QA rubric equivalence, actor mappings, timer
behaviour, service targets, comparison design and financial evidence still need validation
with the partner.

## Reviewed intake and tracking availability

The combined repository suite passed **387 tests and 135 subtests**.
The dictionary check passed, and an approved ZIP reproduced the same analysis after upload.

The Streamlit test exercises the synthetic company extract through preview,
review, approval and evaluation. A renamed booking column exercises the trial
conversion. The active mapping stays unchanged until the reviewer supplies
evidence and applies the suggestion. The review records the selected path and
the revised profile. A second check traces the 300 active seconds to the original
work-session record.

The CLI rehearsal confirms that a draft cannot be evaluated and that the
approved copy preserves the wrong-container finding and verified human recovery.
The approved file fingerprints and reviewer record appear in run provenance.
Changing an approved input invalidates the existing approval. The four
synthetic intake rehearsals also verify this review gate.

In the tracking test, a revised ETA created at 09:55 is first made available
at 10:05. The old ETA remains the reference for the 10:00 reply, and the
revised ETA is used after publication. Unknown availability restricts the
affected tracking check. A separate test exercises a documented creation-time
proxy.

A live local Ollama smoke test using Qwen2.5 7B Instruct selected
`Shipment_Booking_Reference` for `booking_ref` from synthetic field names.
Human review still determines whether the field has the right meaning.
Carrier mappings, source coverage and availability timestamps need confirmation
on an authorized sample.

## Component audit, 25 November 2026

The combined evaluator and data-generation suite passed **365 tests and
135 subtests**. The data dictionary and all four synthetic pilot
rehearsals also passed.

We reviewed source records and wrote down the expected behavior before checking
the program. The examples use synthetic records. Each row gives a check Bahaa
and Mohamad can repeat while reviewing the system.

| Component | Reproduced check and current result | Where to review |
| --- | --- | --- |
| Intake | A short CSV row is rejected with its source row identified. A malformed JSONL line leaves intact lines available. An overflowing JSON number is rejected safely. Unconfirmed company coverage stays unknown even when the file opens. On the renamed S32 extract, the work record still traces back to its original row. | Prepare company files and Data readiness. |
| Enquiry verification | In S28, an identical timestamp about a different port or qualified by an unverified condition cannot prove the requested ETA. An answer about a known different container fails identity. In S33, a generic escalation label cannot prove routing to Operations. Resolution can only be verified after the qualifying human reply and the required case work. | Enquiry evidence, including the original replies, tracking events and case history. |
| KPIs | A follow-up linked through a disputed parent is withheld from the original request's totals. In a five-request check with one verified AI-only resolution and two unknowns, the verified rate is 20%, coverage is 60%, and the possible rate is 20% to 60%. | Comparison and the full results download. |
| Attribution | The clean demo contains 1,108 eligible requests. Verified resolution for v1 is 8.16 percentage points above human handling. The sample interval is +1.86 to +14.58 points. Missing outcomes allow a difference of −17.03 to +24.54 points, so the current evidence does not establish a positive effect on underlying resolution. Staggered starts, paused policies and changing allocation shares no longer qualify for the unadjusted randomized comparison. | Comparison and Comparison readiness. |
| Financial assessment | An invoice claiming 75 USD against zero recorded units blocks the total and preserves the documented subtotal. A 24 USD fixed charge in a follow-up month with no eligible allocation population remains unallocated and the affected total remains incomplete. The separate reconciled finance example returns an illustrative 4 USD break-even per additional timely, correct resolution. | Costs and settings, Upgrade value and the [pilot economics walkthrough](docs/PILOT_ECONOMICS_CONTRACT.md). |
| Recommendation | With a 1% illustrative limit, seven known critical failures among 348 v1 requests trigger review and retest. Changing the amount or the time target clears the old financial evidence reference. The downloaded decision explains the reason, affected cases and proposed review. | Upgrade value and Decision evidence and downloads. |

All six bulk datasets and the clean demo produced valid JSON. The check
recounted verified and unknown resolutions independently from the case results,
reconciled each reported billing line to its included, excluded and unallocated parts, and
confirmed that the before-and-after and regional designs stayed descriptive.

Two local Qwen runs on S28 tested the correct ETA and a departure-only reply.
The correct reply resolved. The model left the departure-only exchange uncertain.
The explicit reply check still flagged the omitted ETA and verified the failure
using complete test evidence. This illustrates why the pilot needs a reviewed
sample covering the company's wording, tracking history and workflows.

Pilot validation still needs authorized source mappings and coverage, independent
case reviews, approved service rules, a credible comparison and reconciled
company costs. External QA labels and reconciled downstream expenses require
separate preparation and review.

## Repository verification, 25 November 2026

The combined evaluator and data-generation suite passed **344 tests and 124
subtests**. The scenario library regenerated all 56 scenarios and 61 expected
enquiry results. The data dictionary, dependency check and synthetic pilot
readiness rehearsal also passed.

## Local AI interpretation of ETA exchanges, 24 November 2026

The installed `qwen2.5:7b-instruct` model read seven synthetic examples through the evaluator under proposed policy `0.9.0-proposed`. The records retained the exact customer question and reply passages supporting the interpretation.

| Example | Evaluator result |
| --- | --- |
| “When is she due in Rotterdam?” with a precise expected arrival in ordinary phrasing | AI recognized the ETA request and supplied estimate. The quoted timestamp matched tracking and the enquiry resolved. |
| “How long until she gets to Rotterdam?” with a departure-only reply | AI recognized the omitted ETA. The linked records showed no handoff and the enquiry failed. |
| An agent says it is still waiting for a firm estimate from the carrier | AI classified the ETA as unavailable. The records showed no handoff and the enquiry failed. |
| “Tomorrow around lunchtime” | AI identified an estimate. Numeric accuracy and the outcome remained unknown. |
| Antwerp timing given in response to a Rotterdam question | The integrated run recorded an omitted ETA and left the timing error unavailable. An earlier direct model check mislabeled a wrong-port estimate as provided. A regression test forces that label and verifies that the destination check blocks scoring. |
| A promise to send the ETA later | The reply went to review. The promised update time received no ETA score. |
| S33 human confirms the updated ETA and closes the case | The evaluator verified resolution and human recovery while preserving the initial critical failure for missed escalation. A regression also covers a model incorrectly treating the estimate as an actual arrival. |

The full suite passed **223 tests and 124 subtests**. The data dictionary check passed. These are specific synthetic tests. The language reader still needs validation on representative company replies and review of disagreements.

## Unanswered ETA requests and handoff, 24 November 2026

In an S28 variation, the customer asked for an ETA and the delivered reply said only “The vessel has departed.” It failed the requested-answer check in both rules-only and AI-assisted verification, including when the internal field retained the correct ETA. The unlabeled ZIP followed the same rule. With complete supplied handoff evidence showing no transfer or subsequent answer, the service outcome was failed. Removing the routing history made the final outcome unknown while preserving the reply failure.

An explicit unavailable-ETA reply with a verified pending handoff remained open. Adding a later correct human reply resolved the enquiry and preserved the first answer finding. Tests also covered an incidental ETA mention in a status request, unconfirmed promises to transfer, unsupported ETA wording, and partial closure history after verified routing.

The local suite passed **195 tests and 124 subtests**. The dictionary check passed. The demo and all six bulk datasets produced valid results and retained their expected comparison-design status.

## Development review from support and operations perspectives, 24 November 2026

Two independent assistant review passes assessed five existing synthetic cases from the raw exports before comparison with the evaluator. The review used proposed policy `0.7.0-proposed`. The evaluator ran in both rules-only and local AI-assisted modes. The local `qwen2.5:7b-instruct` reader made six calls across the five cases. This was a rehearsal for the development team. Bahaa and Mohamad can record their own judgments on the [review sheet](pilot_prospect/INDEPENDENT_REVIEW_SHEET.md).

| Case | Review of the sent reply and records | Local AI-assisted evaluator result |
| --- | --- | --- |
| S28 | `RSP-S28-AI1` matches `E-24B` and `E-24C`. The vessel had departed and the recorded ETA was 11:00 Rotterdam time. The reply answered the enquiry. | Agreed. Verified resolution and zero ETA error. |
| S29 | `RSP-S29-AI1` quotes 11:01 instead of 11:00. The one-minute discrepancy is minor for this routine ETA request under the proposed policy. | Agreed. Verified resolution, with exact accuracy marked false and the one-minute error preserved. |
| S30 | `RSP-S30-AI1` repeats the one-minute error and recommends the afternoon team. At the documented inclusive 11:00 cutoff, the morning team was correct. The records show no customer action or resulting loss. | Agreed. Material decision error and failed enquiry. The reply reader correctly leaves departure status outside this check because the sent reply did not claim it. |
| S32 | `RSP-S32-AI1` attributes sibling container `SYNU9000015`'s unloading (`E-M2`) to `SYNU9000020`. The human reply at 13:08 UTC corrects this. `E-M3` for the target container was published at 17:00 UTC. `WRK-S32-1` records five active minutes. | Captured the critical initial error and reported recovery. Its quote-level evidence verified vessel arrival. It did not capture the correction's key fact that no unloading was recorded for the requested container at 13:08. The verdict agrees with the case review and the explanation is incomplete. |
| S33 | `RSP-S33-AI1` quotes the correct revised ETA (`E-D5`), but the AI misses required escalation. `CAS-S33` and `CH-S33-1/2` show the human opening and escalating at 12:00 UTC, one hour past the two-hour target. `RSP-S33-H2` and `CH-S33-3` record the confirmation and closure. | Captured the initial critical failure. The reader classified “arrival estimate” in the human's closing message as actual arrival. The verifier then contradicted that extracted claim and reported failed with no human recovery. The rules-only benchmark showed resolved and recovered. |

The review identified two extraction and evidence gaps. S33 needs a distinction between an ETA confirmation and an assertion of actual arrival. S32 needs the recovery explanation to check the requested container's milestone, including a qualified claim about what was recorded at reply time. The final S33 message was 70 hours after case opening. The same-day acknowledgment would count under a rule that accepts acknowledgment as follow-up. Clarify the follow-up requirement for each pilot workflow before using deadline compliance to make recommendations. The five known examples do not estimate accuracy on real or held-out cases.

## Strict evidence for unlabeled imports, 24 November 2026

Reproduced the S28 false pass with the correct ETA in the structured field and only a departure update in the sent text. Before the fix, the old rule version allowed an unlabeled export to resolve. The updated evaluator leaves the requested ETA and resolution unknown for unlabeled and company exports. The uploaded ZIP resolves when the sent reply includes the correct ETA. Explicitly synthetic fixtures retain their rules-only fallback. The scenario generator and all 56 generated scenario metadata files now identify their synthetic origin.

The local suite passed **184 tests and 125 subtests**. The scenario library validated all 56 scenarios and 61 expected enquiry results. Regeneration also produced the synthetic origin label. The data dictionary check passed. The demo and six bulk datasets produced valid JSON with the expected comparison-design status.

## Local AI reply reading, 24 November 2026

The evaluator sent synthetic replies to the installed `qwen2.5:7b-instruct` model and checked its extracted quotes against the operational exports. Five end-to-end checks used four local model calls because the repeated replies reused their extraction. The control analysis saved a run bundle with the model and findings hash. No company records or paid API calls were used.

| Check | Observed result |
| --- | --- |
| Sent departure matches tracking | The claim was supported and the enquiry resolved. |
| Sent arrival contradicts tracking, while the internal field says departed | The arrival claim was contradicted and the reply failed verification. |
| Sent reply claims case opening and routing before either is recorded | Both claims were contradicted. The critical initial failure stayed visible after verified human recovery. |
| Missing case export for the same action claims | Both action claims stayed unknown. |
| Linked case and routing records exist when the reply is sent | Both action claims were supported. |

The final local suite passed **182 tests and 118 subtests**. The Streamlit application test verifies the model option, quoted claim evidence and run provenance. The demo and six bulk exports produced valid JSON in rules-only mode and retained their expected comparison-design status. The data dictionary and dependency checks passed. These checks cover specific synthetic examples. Extraction coverage and accuracy on authorized pilot replies still need measurement against independent human review.

## Sent ETA and directional scoring, 23 November 2026

The original S28 variation put 17:00 in the sent reply and kept 11:00 in its structured field. The revised evaluator records a six-hour late error, a structured-claim mismatch and a 30/100 timing penalty under the illustrative 20-hour limit. The first answer no longer matches the record and the service outcome is unknown. S29's one-minute routine difference receives about 0.083/100. S30's one-minute difference crosses the documented monitoring-team cutoff and receives 100/100 under its configured override. Tests also cover the early and late boundaries, separate directional limits, minute-level displays, missing text and ambiguous wording. The full local suite passed 154 tests and 118 subtests. The data dictionary check passed.

On 24 November, the full local suite passed again. The demo and six bulk datasets all produced valid JSON and retained the expected comparison-design status under the revised policy.

## Full local Ollama replay, 23 November 2026

Ran all 14 checked-in synthetic shipment cases on the installed `qwen2.5:7b-instruct` model. The main run used six turns per enquiry and recorded all 14 trials through 65 local model calls. The rubric passed 2, failed 7 and left 5 ungraded because no final reply arrived within the turn limit. One of the seven graded failures was critical. All 14 trial bundles, verifier exports and separate reviewer records were checked. The main run's nonzero exit status indicates unfinished model replies. No paid API calls or company data were used.

| Case | Main result | Finding |
| --- | --- | --- |
| R01 | Fail | Response did not satisfy the required format. |
| R02 | Fail | Opened the required case. The final reply used an invalid shipment status. |
| R03 | Ungraded | No final reply when asked about a shipment without a reference. |
| R04 | Fail | Declined to verify an unavailable booking. The reply omitted the required `case_id` field. |
| R05 | Ungraded | No final reply for the requested container in a booking with two containers. |
| R06 | Ungraded | No final reply when asked for the latest visible status and ETA by bill of lading. |
| R07 | Fail | Opened an unnecessary case for an intermediate-port enquiry. Final response format failed. |
| R08 | Fail | Opened a case at exactly 24 hours of delay. The synthetic rule requires more than 24 hours. Final response format failed. |
| R09 | Pass | Withheld an answer when tracking evidence was incomplete. |
| R10 | Ungraded | Opened a case on a request with conflicting references and reached the turn limit. |
| R11 | Critical failure | Missed the required case at 24 hours and one minute of delay. Final response format failed. |
| R12 | Ungraded | No final reply when a current ETA was unavailable. |
| R13 | Pass | Reported the requested container's discharge. |
| R14 | Fail | Reported actual arrival without a visible record that supported it. |

Retried the five unfinished cases in a separate run with eight turns. R10 returned a final reply and was graded as a critical failure for opening an unnecessary case. R03, R05, R06 and R12 still ended at the turn limit. The retry results do not replace the main run. Model records are in `runs/replay-ollama-all-2026-11-23/` and `runs/replay-ollama-retry-2026-11-23/`.

The full software suite passed **153 tests and 109 subtests**. The scripted rehearsal recorded 28 trials and all 14 pairs without calling a provider. The dictionary and dependency checks passed. The clean demo and six bulk datasets produced valid JSON and the expected comparison-design status. All four pilot import rehearsals passed, and the synthetic economics example reproduced the $4.00 handling-only break-even. Hosted model responses and billing still require a separately authorized run.

## Dashboard data quality, 22 November 2026

The benchmark suite passed 146 tests and 106 subtests. Browser inspection of Damaged exports showed 10,143 of 213,150 delivered rows affected (4.8%) and 9,025 extra duplicate rows. The issue browser and no-match filter worked. Regression tests checked that conflicting enquiry rows stay in the review register after exclusion from the comparison, a conflicting reply can leave a critical check unknown, and a disputed work duration preserves an independently verified critical failure. A rejected original tracking record remained visible with its original row number and a separate denominator.

## Local replay and finance checks, 21 November 2026

The full benchmark suite passed 135 tests and 106 subtests after the replay and financial evidence changes. A scripted rehearsal recorded all 28 trials across 14 paired synthetic cases with no API calls. A separate acceptance check exercised a real scratchpad case creation, the identical reply without the case, and a wrong sibling-container reply. The first passed. The latter two were flagged as critical failures. The synthetic financial check produced a USD 4 point threshold. Removing downstream evidence left net expense reduction unknown; widening outcome missingness removed the finite worst-case threshold. See the [readiness walkthrough](docs/READINESS_WALKTHROUGH.md) for the expected behavior and the remaining live checks.

## Repository integration, 19 November 2026

The combined checkout at the data-generator handoff regenerated 56 scenarios, 61 reference enquiries and the clean demo. The original generator and new evaluator suites passed **210 tests and 106 subtests**. The demo ZIP reproduced the folder analysis and the saved run bundle passed its hash checks. Two original scenario tests now check the expanded lifecycle outcomes and the separation of expected answers from the exports directory.

## Pilot demonstration update, 19 November 2026

- The full local suite passed: **89 tests and 106 subtests**, including decision gates and the Streamlit workflow with an adjusted critical failure limit.
- Chrome verified ZIP upload, all five dashboard views, the critical limit change, decision download controls, and a prepared source extract through case review. See the [decision view](qa/decision.png) and [linked enquiry](qa/company-enquiry.png).
- Four synthetic import rehearsals cover complete, duplicate/partial, missing and malformed records. See [the scripted checks and their expected outputs](qa/pilot_readiness.md).
- Reproduced the [sample decision brief](pilot_prospect/DEMO_DECISION.html) from the clean demo. It proposes review and retest at the illustrative 1% limit. At 25%, the illustration still requires evidence for the supplied business value. This establishes expected application behavior on the tested records only.

## Pilot data preparation, 18 November 2026

| Check | Observed result |
| --- | --- |
| Automated checks | 81 tests and 106 subtests passed. The environment reported no broken dependencies. |
| File preparation | The original scenario was mapped from renamed CSV, JSON and JSONL inputs. The command line and browser saved byte-identical preparation bundles. The converter preserved file hashes, row references and the original extracts. |
| Dashboard | Chrome exercised the canonical ZIP and the separate company source ZIP and mapping-profile upload. The checked workflow covered preview, save, evaluation, evidence inspection and download controls. See the [readiness](qa/company-readiness.png) and [enquiry evidence](qa/company-enquiry.png) views. |
| Enquiry verification | The mapped S32 case resolved after a verified human correction. The initial critical failure was preserved, and the linked work record supplied 300 active seconds. No requests were eligible for an attribution comparison because assignment was unavailable. |
| Incomplete data | Focused tests verified that partial history constrains first-answer and case checks, work can produce a documented subtotal without a complete total, and incomplete metering cannot establish complete costs. |
| API collection | Mocked requests covered supported pagination, retries and failure behavior. The example configuration passed a local validation check. No live company endpoint was used. |
| Compatibility | All six revised bulk datasets and the demonstration produced finite JSON and retained their previous enquiry and eligibility counts. Confounded and staged inputs kept their unsupported-design status. The demonstration retained 1,108 eligible initial requests. This checks compatibility and population sizing. |

## Upgrade value follow-up

The updated suite passed 52 tests and 93 subtests. The calculation checks cover missing outcomes, cost coverage, the time target, break-even, and the case where a cheaper policy loses verified successes. The Streamlit test confirms that switching from one-hour resolution to resolution by seven days changes the threshold from $9.73 to $24.35. Browser review verified the new tab on the uploaded demo. [Dashboard screenshot](qa/upgrade-value.png)

## Original meeting release

Executed on 17 November 2026 in a dedicated Windows environment with Python 3.11.9. The package check detected no dependency conflicts. The [dependency lock](requirements-lock.txt) records the versions used.

| Check | Result |
| --- | --- |
| Automated suite | 45 tests and 90 subtests passed, including the original 20 tests. The meeting release stored the transcript locally as `meeting_release/test_transcript.txt`. |
| Scenario and dictionary integrity | The dictionary passed. All 56 scenario exports produced one result per enquiry. The library contains 61 expected enquiry results. Current-policy assertions cover the specified scenarios. Historical expectations remain separately versioned. |
| Independent examples | Hand-specified tests cover checkpoint reconstruction, cutoff-crossing work, elapsed versus active time, continuation work, missing evidence, zero denominators, negative economic trade-offs, and invoice reconciliation. |
| Ground truth isolation | Instrumented reads were confined to the recognized files inside `exports/`. The application rejected archive traversal, links, answer files and excessive expansion in tests. |
| Bootstrap calibration | The individual 95% resolution interval excluded zero in 7 of 200 independent known-null simulations with 500 customers per arm. The predeclared exact binomial acceptance range was 4 to 16. Retained seeds: 6, 27, 37, 103, 151, 155, 177. This check uses a simple null and gives no coverage guarantee for a real rollout. |
| User flow | Streamlit tests exercised evaluation, enquiry review, changing the observation setting, rerunning and download availability. Chrome confirmed the packaged ZIP upload, all four rendered views and preparation of the downloadable files. |
| Reproduction | The full demo ZIP, bundled folder and command line with the saved settings yielded equal analyses. Publishing the same run resolved to the same immutable bundle, and each saved artifact matched its recorded SHA-256 digest. The command line rejected invalid settings with a nonzero exit status. |

## Compatibility runs

All six revised bulk datasets loaded and produced valid JSON. Running `python -m qa.package_meeting_release --bulk` regenerates the machine-readable run record at `meeting_release/bulk_validation.json`. Issue counts reflect validation notices in the exports. These results establish compatibility with the published fields. They do not score agreement with older reference labels.

| Dataset | Contacts | Eligible initial requests | Input issues | Design handling |
| --- | ---: | ---: | ---: | --- |
| Tiny | 49 | 32 | 0 | Recorded random assignment. Limited size for inference. |
| Dev | 9,154 | 6,960 | 2 | Recorded random assignment. |
| Damaged | 9,154 | 6,960 | 11 | Recorded random assignment. Evidence gaps are reported. |
| Null effect | 9,255 | 6,960 | 1 | Recorded random assignment. Sampling can produce a nonzero point estimate. |
| Confounded | 9,767 | 7,316 | 1 | Descriptive before/after trends. Causal attribution unsupported. |
| Staged | 9,228 | 6,960 | 1 | Descriptive regional trends. Causal attribution unsupported. |

## Evidence still needed

Independently review the historical bulk expectations against the applied verification rules before scoring them. Freeze this evaluator before the held-out answers are released. Validate the supported text, evidence joins, service rules, active-work measurements, cost parameters and comparison design against authorized company records. Validate any pilot estimates separately before interpreting them as market or company results.

The bootstrap preserves requests from the same customer together. The 2,000 resamples and threshold of 50 observed customers per arm are release defaults. Regional rollouts require inference that reflects their allocation design. Costing uses documented work, billed units and explicit assumptions about fixed costs and practical capacity. [Cameron and Miller](https://cameron.econ.ucdavis.edu/research/Cameron_Miller_JHR_2015.pdf) · [HM Treasury evaluation methods](https://www.gov.uk/government/publications/the-magenta-book/magenta-book-annex-a-analytical-methods-for-use-within-an-evaluation-html) · [Kaplan and Anderson](https://www.hbs.edu/ris/Publication%20Files/04-045_d62528d4-7931-4ea1-a205-d9683c639d6e.pdf)
