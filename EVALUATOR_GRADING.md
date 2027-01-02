# Verifying and grading shipment enquiries

The grading layer accepts a request type and verified evidence from the shipment evaluator. Its versioned policy determines which checks apply and how to grade them. The initial request types are shipment status, arrival coordination and shipment delay. A new request type can reuse existing grading methods by declaring its criteria in the [policy](evaluator/policy.json). This follows the practice of choosing the scoring format per metric. [ServiceNow evaluation metrics](https://www.servicenow.com/docs/r/intelligent-experiences/mon-ai-evaluation-metrics-reference.html)

| Check | Grade |
| --- | --- |
| Shipment identity | Verify that the reply covers the requested shipment or container. A proven initial failure receives a critical flag. |
| Milestone status | Check a status claim against the linked tracking evidence when it is part of the reply or request. |
| Requested ETA answered | Check whether the reply supplied the time the customer asked for. Record any verified human handoff and the eventual outcome. |
| ETA accuracy | Record the signed time difference from the carrier's reference. When the case has a documented decision cutoff, check whether the error changes the decision. |
| Arrival coordination | Independently check whether the reply names the right monitoring team for the documented cutoff. |
| Escalation and follow-up deadlines | Check the exact deadline and measure the seconds overdue. Completion at or before the deadline has zero lateness. |
| Initial escalation steps | Check each expected action. Award partial credit when the step evidence is complete and some steps are met. Keep proven critical omissions visible. |

An established false applicability condition produces `not_applicable`. A missing condition or missing evidence produces `unknown`. Supply a failed check or missing action as false only when the evidence establishes it. Leave unverified values absent or null. A measurable ETA error can still have unknown severity when the customer's context is incomplete. Each result includes the policy version, the checks, their source references, and the independently verified outcome where supplied. A severe initial handling failure stays visible when a later human correction resolves the request.

## Read sent replies with local AI

With Ollama running, expand **Read sent replies with local AI** in the dashboard and enable the reader. Select an installed local model and start with **S28 · Vessel status and ETA**. The command line accepts the same option.

```powershell
.\.venv\Scripts\python.exe -m evaluator --exports datagen/datasets/scenarios/S28/exports --ollama-model qwen2.5:7b-instruct
```

The local model reads the customer question and sent reply together. It can recognize an arrival-time request in ordinary phrasing and distinguish an estimate, an omitted answer, an explicit statement of unavailability, and wording that needs review. It supplies verbatim quotes from the question and reply. The evaluator parses supported absolute timestamps from the quoted reply and compares them with tracking at send time. It keeps possible conflicts, such as a quote about the wrong destination, out of the numeric ETA check. Relative or imprecise estimates can be recognized as an answer while their accuracy remains unknown.

The model also extracts quoted shipment status and completed action claims. The evaluator verifies them against the correct shipment's historical tracking and the linked case records. A claim about opening a case or routing it to operations is checked even for enquiries that had no escalation requirement. The **Enquiry evidence** tab shows the quoted question and reply, classification basis, verdict, and source references. The original reply and any human recovery remain visible.

**Any wording of a status or a time can count, after two equal answers.** Code first splits the reply into sentences and replaces what it knows itself: references, places and times become roles such as `[port of loading]` or `[time]`. The local AI then gets a short question about each sentence: which step does it report, and what does each time stand for? A second question asks to confirm the answer ("Does the sentence say that the container has been taken off the ship?"). Only two equal answers count. Our lists of English words are no longer needed as proof, but an exact word for another status in the same sentence still blocks the reading (`evaluator/sentence_reader.py`). Code, not the AI, reads the digits and month names of a time, in English, French and Arabic (`evaluator/stated_times.py`). This needs a field setup that describes its statuses (`status_meanings`; so far shipping) and the local reader. The hosted readers below still read whole replies.

**A stated fact that nobody checked keeps the enquiry unknown.** This holds for a sentence without two equal answers, a rough time such as "around 16 March", a time without a time zone, and a time that no record covers, such as a deadline. The evidence names the reason. With the fixed rules alone, any time that no rule read keeps the enquiry unknown too, but a status in an unfamiliar wording can still go unnoticed. Only the AI finds those.

**A date without an hour counts as the whole day.** "She arrives on 16 March" is right if the record falls on that day. Otherwise the error has a low and a high end: with a record of 16 March 10:00, "15 March" is wrong by 10 to 34 hours. Prices and counts use both ends. The company says whether its dates mean the day at the port or in UTC (`dates_in` in the criteria document). Without that answer a date counts only if both give the same result. A time limit that falls inside the day stays open (`WholeDay` in `evaluator/stated_times.py`).

**The company says from how many hours on a wrong arrival time counts as failed** (`eta_failed_after_hours` in the criteria document). Beyond it the check is unmet and the reply fails, whatever the timing score says. For a date without an hour only the low end of the error counts. Without this entry, and for differences between the accepted one and the limit, the result stays unknown and the reason names the entry.

**The company explains the words in its case records** (`cases` in the criteria document: `passed_on`, `solved`, `not_solved`). Until then an unfamiliar status, queue or closing code keeps the check open, also as proof that nothing happened, and the result page names the words. Once words for passing on are named, every other word means something else (`evaluator/case_words.py`).

**An enquiry is done with its last right answer and its last closed case.** A delay that is recorded only after that asks for no escalation. If the answer was wrong, or a case was still open, it does.

**A delay that is over asks for no escalation.** The shipment has arrived if its arrival is recorded, or if one of its containers was already recorded in a later step at the destination. The record of the arrival itself often comes later.

**No step can have happened at a time that lies ahead.** "Our system shows arrival on 30 January", sent on 1 January, announces an arrival. If the AI reads it as "has arrived", code refuses: the sentence then states no status, and its date is checked as an arrival estimate. If the AI insists that the step has happened at that time, the sentence stays open.

**The last answer counts, in any wording.** A message of staff about an open case is an answer if it states a status, an action or a time. The word lists or the AI reader recognise it. A first answer that was wrong stays visible in its own measure.

**A reply that only asks the customer for something states nothing**, so nothing in it can be wrong, and it has no possible price. It needs the label "clarification", no number, time, status or action that the fixed rules see, and for each sentence two answers of the local AI that it only greets, thanks or asks (`states_nothing` in `evaluator/sentence_reader.py`). Without the AI it stays open.

**A contact that is missing from the list of groups may follow up on an earlier enquiry of the same customer.** It is never linked by a guess. It adds a possible repeat, possible errors and possible costs to each enquiry that it may belong to (`possible_follow_ups` in `evaluator/cohorts.py`).

**An enquiry is solved only if the customer did not have to ask again** (`evaluator/asked_again.py`). Every later contact of the customer about the same shipment inside seven days goes through three questions:

1. **Does it ask for the same thing?** The word rules and the local AI compare both messages. The AI needs two separate answers that agree, and it may not contradict the rules or the topic label of the contact. The same customer and the same shipment are never enough.
2. **Did the records hold anything new since the answer?** Code compares the status and the expected arrival at both moments. If nothing changed, the answer did not settle the request, and the contact counts as a repeat.
3. **If there was news, the company decides** whether asking again counts (`repeat_counts_after_news` in the criteria document). Without its answer the result stays unknown, and the result page says how many enquiries wait for it.

A customer who writes that the request is still open, or who asks again before a right answer came, always counts. If nobody can tell whether a later contact asks for the same thing, or whether it is about the same shipment, the enquiry is unknown instead of solved, and a person can answer it in the sheet of open checks.

**A past event is compared with the record of that event.** "Unloading is finished. The ship arrived on 7 February at 10:00 UTC." states two things. The unloading is compared with the present status, and the arrival with its own record.

The reader is opt-in and uses the local Ollama service. One reply needs about eight short questions besides the two readings of the whole reply. Equal sentences are asked only once. Duplicate question and reply pairs reuse their interpretation within a run. Identical replies also reuse their shipment and action extraction. Both tasks share the model-call budget, which defaults to 25 calls, which is enough for a few replies. A local reader has no upper limit; a hosted one stops at 500. Unclear or unavailable model results leave unsupported findings unknown. Use a reviewed set of replies to measure missed, misread and unsupported claims before relying on the results for a pilot. Saved analysis runs record the model and the findings used. A new local inference may produce different findings. [Ollama structured output documentation](https://docs.ollama.com/capabilities/structured-outputs)

**When the fixed rules and the AI disagree on a fact, a person decides.** If the rules read an arrival time and the AI reads none, or reads it in another passage, the arrival check becomes unknown instead of following the rules. If one side reads a status that the other does not, the status check cannot pass. The reply is marked for review and both readings are listed in `reading_disagreements.csv`, in the result file and in the app. An AI that is unsure, or rules that find nothing, is no disagreement. A fact that both sides read the same way still counts, so another verified error in the reply still fails it.

## Read sent replies with a hosted model (synthetic benchmarks only)

The same reader interface can call OpenAI or Anthropic instead of Ollama. Every provider passes
through the same local checks: schema validation, exact quotes from the original question and reply,
and the evaluator's own verification of each claim against the records. Rules-only remains the default.

```powershell
.venv/Scripts/python.exe -m evaluator --exports datagen/datasets/scenarios/S28/exports --claim-provider openai --claim-preflight
.venv/Scripts/python.exe -m evaluator --exports datagen/datasets/scenarios/S28/exports --claim-provider anthropic --claim-preflight
```

- **Requests.** OpenAI uses the Responses API with strict structured output (`text.format`) and
  `store: false`; Anthropic uses the Messages API with `output_config.format`. The reader sends only
  the synthetic question and reply text and has no tools. Fixed official endpoints, finite timeouts
  and no automatic retries.
- **Limits.** `--claim-model` (initial candidates `gpt-6-luna` and `claude-haiku-5-5`, no silent
  substitution), `--max-claim-reads` (default 25, a hard cap on attempted requests),
  `--claim-max-output-tokens` (default 1,000 per call) and `--claim-max-usd` (default $0.50
  estimated local spend stop, from a dated rate card; `--claim-rate-card` supplies rates for another
  model). One cache and budget per run is shared by reply extraction, ETA interpretation and
  checkpoint re-evaluation. `--claim-preflight` validates the exports and limits without a key,
  opt-in or network use. The same run controls appear in Streamlit under **Read sent replies with a hosted model**.
- **Eligibility.** Hosted reads require a reviewed synthetic fixture whose loaded records match the
  project fingerprint register. Approved company and mapped inputs can use the rules or local Ollama.
- **Failures.** Missing key, model unavailable, refusal, truncation, malformed schema, unsupported
  quote, timeout, rate limit, transport error, exhausted budget and unaccounted usage are reported
  separately; the affected evidence stays unknown or needs review.
- **Records.** The run records provider, model, prompt and schema version, read counts, usage
  (including provider cache and reasoning tokens where reported), estimated spend and sanitized
  failures. Unknown usage is recorded as unknown, never as zero. Keys, raw provider payloads and
  reference answers are never logged or exported. Evaluator inference cost is reported separately
  from the cost of the support deployment being evaluated.

**OpenRouter** is the provider for the comparison with stronger models. It serves every reader of the project, not only the
reply reader: `--recommend --hosted-model <name> --spend-up-to <dollars>` and `python -m validation.compare_models`. The
rules, the setup and the order of the tests are in [docs/HOSTED_MODELS.md](docs/HOSTED_MODELS.md).

The live smoke test uses an authorized key and explicit billable opt-in. See the
[provider smoke instructions](docs/REPLAY_QUICKSTART.md#paired-reply-reader-smoke) and
[test report](TEST_REPORT.md). Carrier transcript use would require a separate authorized workflow.

## What was said, whose action it was and when it happened

- **Quotes are grounded in the sent reply.** Every quote a reader returns must locate one unique clause in
  the original sent text. The whole clause is checked (subject, action, negation, promise versus completion,
  event type, milestone and location). A courtesy such as "Thank you for your message" never earns a status
  or action. Unsupported wording, ambiguous clause boundaries and repeated quotes go to review. A pickup or
  appointment time is not a vessel ETA even when the timestamps match.
- **References in the text decide the shipment.** Labelled booking and bill-of-lading numbers are recognized
  even when they are absent from the data (`verification.reference_patterns` in the policy adds carrier
  formats). Another shipment's reference contradicts the claim; an unknown one needs review. Structured reply
  fields and agent logs cannot override the reference in the sent text.
- **Bookings with several containers follow two rules.** If the customer names a container and the reply names only
  its booking, the reply counts as the right shipment (`match_level: booking`) and is still checked against the
  records of **that container**. If the customer names the booking, its status counts only when every container has
  it. If the containers differ, or the container list may miss one, the status is unknown, never contradicted. A
  reply that names another container stays a critical failure. If the containers differ, the company can say which one
  gives the status of the booking (`status_if_units_differ`): `newest` for the newest event, `slowest` for the container
  furthest behind.
- **A mistyped number stays unknown unless the company accepts a rule.** With `mistyped_numbers: true`, a number that is
  one typing mistake away from exactly one shipment of the same customer is read as that shipment (`read_as` in the
  result). A number of another customer, an incomplete shipment file, two shipments that fit, or another number that
  staff confirmed later rule this out. A number that we read never proves a reply about the wrong shipment.
- **A reply about another shipment of the same customer fails**, as before. Because the customer may have given the wrong
  number, the sheet of open checks asks a person which shipment was meant (`meant_item`).
  **One exception:** if an earlier answer was about the number that the customer gave, and then a *person* of the company
  answers about another shipment of this customer, the result is unknown. Staff may have found out what the customer
  meant, or looked at the wrong shipment, and no record says which. The same question settles it.
- **Action occurrence and actor are separate.** "I opened case CAS-V1" is checked for whether the case was
  opened and, separately, whether the sender opened it (`occurrence`, `actor_claim`, `actor_attribution`).
  Passive wording can verify occurrence without crediting anyone. A confirmed unique creator can disprove a
  first-person claim; partial history leaves it unknown. The graded `sent_action_claim` carries
  `actor_confirmed`.
- **Every customer-facing reply is eligible for checks.** `verification.replies` lists each observed sent reply by
  `response_id`, with speaker, scope, references, criteria and review state. A later fix marks the final
  resolution and keeps the earlier error. `any_reply_critical_ai_failure` reports a critical AI failure on any
  reply, separately from the initial-failure flag. `verification.reply_coverage` shows when a reader budget
  left replies unexamined; identical model reads are cached within a run.
- **Deadlines have explicit states.** `verification.deadlines` classifies the escalation and follow-up
  deadlines as on time, late, missed, pending, unknown or not applicable from the trigger or case-opening time
  under the versioned policy. A reply at the exact deadline is on time. Absence after the deadline in complete
  logs is missed; before it, pending; with insufficient coverage, unknown. A courtesy or generic
  acknowledgement does not satisfy follow-up.

## Measures, populations and company QA

Every group measure in JSON, CSV, HTML and Streamlit uses one definition: key, label, population, basis,
numerator, denominator, assessable and unknown counts, coverage, missing-evidence bounds (kept separate from
sampling intervals), the window, and source-linked episode IDs split into numerator and denominator-only
records. An empty denominator gives null with a reason.

- **Assigned comparison** keeps the original recorded policy, in-scope roots in the study period and full
  follow-up through the checkpoint (seven days by default), with separate exclusion counts.
- **One main measure.** The company names it before the results (`outcome` in the criteria document, `main_measure` in
  the analysis settings; solved enquiries by default). Its difference counts if the 95% interval excludes zero. Each of
  the four other measures needs the 98.75% interval (Bonferroni), because among many measures one differs by chance.
  Every interval states its own confidence. A decision on another measure than the main one stays open.
- **Descriptive operations** (`operational_metrics`, Streamlit **Operations and QA**) covers confirmed
  in-scope roots including unassigned ones, at the data cutoff. It never feeds the causal comparison, upgrade
  valuation or recommendation.
- **Continuations and repeat contacts** follow the validated chain and must pursue the same unresolved need on
  the same shipment and milestone; a new question or a newly published estimate does not qualify on identity
  alone. An enquiry with a repeat inside seven days is not solved, also when a later reply was right (see below).
- **Measures** include factual accuracy and relevance separately, first-answer success over assessable replies
  and over all eligible roots (legacy keys and the existing Upgrade priority are kept and labelled), case
  opening, routing, actor confirmation and each deadline, critical AI failure on any reply, human recovery after
  a critical initial failure, verified human corrections of other errors, time to first delivered, first
  substantive and first verified useful answer (median and 90th percentile, linear quantiles; an optional
  first-reply target, unset by default), resolution time, and human work and cost.
- **Company QA** (`company_qa.csv` plus an approved `company_qa_mapping` in the export metadata) is the reference
  for its own rubric. Rows pair with the evaluator's verdict only for the same reply (by response ID), criterion,
  rubric and time basis; agreement, both kinds of disagreement, unknown, unmatched, incompatible and conflicting
  rows are counted, with sample coverage. Reviewer identities and comments are never copied or sent to a model.
  Without QA labels the evaluation runs normally.

## Timing score configuration

### Verify the sent ETA before scoring

The benchmark checks the ETA the customer received against the same shipment milestone in the tracking snapshot visible at send time. It can read an explicitly labelled ETA in a timezone-qualified ISO timestamp or supported English date and clock wording. Destination-local wording needs a named port and its configured time zone. The local AI adds every other wording that states a day, an hour and a time zone (see above). A date such as 03/04 counts only if the company says in its criteria document which comes first (`day_first`), and a place can have other names there (`also`). Multiple conflicting times and unclear dates or offsets need review. Claimed values from the structured export remain visible when they disagree with the sent ETA. A minute-level display can match tracking at the stated precision, while the raw signed difference and any documented cutoff check use the underlying instants.

Some synthetic fixtures contain a placeholder message and a structured claim. The rules-only evaluator can use that field when the export matches a reviewed synthetic fixture. Such a result shows `legacy_structured_claim`. Company exports and exports of unconfirmed origin, including uploads with an absent origin, require a verifiable sent ETA when the customer requested one or the reply mentioned one. A missing or unsupported ETA leaves that check unknown, even when a structured field supplies a timestamp. The export's rule version identifies its rubric. The same verification checks can later be calibrated to the carrier's actual text or transcripts. A forecasting study would compare its forecast with the eventual actual event for the same milestone and track the forecast's lead time. [DCSA port-call timestamp definitions](https://reference.dcsa.org/content/standards/releases/port-call/v2/pc-v2-use-cases) · [Veenstra and Harmelink's Antwerp ETA study](https://ris.utwente.nl/ws/files/275305413/Veenstra2021quality.pdf)

### Check whether the ETA question was answered

When the customer explicitly asks for an ETA and the reply only gives a shipment status, mark **Requested ETA answered** as unmet. For example, “The vessel has departed” is a clear omission in response to “When will it arrive?” ETA accuracy has no numeric error to report because the customer received no ETA. The same treatment applies to a clear omission in a labeled synthetic case. Historical structured fields are still available for explicitly synthetic placeholders.

The reply can explicitly state that the ETA is unavailable. The evaluator checks a handoff against the linked run or case routing evidence, including its coverage and the observation cutoff. A verified pending handoff is open. If the records cover the workflow and show neither a handoff nor a later answer, the service outcome fails. Incomplete handoff coverage can leave the outcome unknown while the omission is still recorded. A later verified answer can resolve the case. The initial reply remains visible. Empty transcripts and unsupported wording need review before the evaluator can say what the customer received. The checks cover supported English phrasing and the configured workflow.

### Apply the shipping decision context

For directional grading, signed error is the sent ETA minus the reference ETA. A negative value means the reply quoted an earlier time. A positive value means it quoted a later time. Select the early or late limit based on that sign. The **timing failure score** is `100 × min(1, absolute error / selected limit)`. An exact match receives 0 and either boundary receives 100, as do values beyond it. The accuracy score is `100 − timing failure score`. Deadline grading remains a separate one-sided method. The configured `zero_score_on_cutoff_crossing` option makes a confirmed decision-boundary crossing a full timing failure for that criterion. When the governing cutoff is unavailable, the result only reflects the time difference.

Since `0.6.0-proposed`, the policy uses **20 hours on either side** for the synthetic benchmark and turns on the cutoff override for the arrival-coordination case. A six-hour early or late error has a 30/100 failure score under that curve. The same case has a 100/100 score when an approved decision boundary is crossed and the override applies. The band is an engineering example to exercise the wider scale. Exact correctness, operational severity, eventual resolution and verified monetary impact retain their own evidence.

| Situation | Evidence that determines the relevant timing harm |
| --- | --- |
| Routine tracking | Compare against the quoted milestone and current published estimate. Use symmetric limits until the workflow provides evidence of meaningful directional harm. |
| Dispatch or staffing | An early claim can trigger a truck or staff before they are needed. Check the actual readiness event, recorded dispatch decision, booking window and any delay or waiting expense. [Maersk truck waiting time](https://www.maersk.com/news/articles/2023/06/05/truck-waiting-time-fee-announcement) |
| Pickup appointment or last free day | A late claim can delay an otherwise possible pickup or lead to a missed slot or paid storage. Use the actual release and availability times, appointment records, last free day and any reconciled charges. [Maersk free-time details](https://www.maersk.com/support/faqs/access-demurrage-and-detention-details) · [Maersk appointment and dispute evidence](https://www.maersk.com/local-information/north-america/united-states-of-america/import) |

For a company profile, review dated examples on each side of the correct time with support and operations. Record which errors would change the action and verify realized consequences with finance where available. Choose separate early/late limits only if the workflow evidence supports a difference, and confirm them against independent cases near each boundary before using the scores in a decision. Use the applicable container readiness or release evidence for pickup decisions. The vessel ETA and pickup readiness refer to different events. [Maersk import release instructions](https://www.maersk.com/de-de/support/faqs/2025/09/05/how-can-i-submit-my-import-container-release-instructions)

## Run from exported records

From this folder, with the benchmark dependencies installed, run:

```sh
python -m evaluator --exports datagen/datasets/scenarios/S30/exports
```

The verifier reads the whitelisted shipment, tracking, enquiry, agent and case records inside the supplied `exports` folder. It checks shipment ownership and container identity, then compares the first answer against the tracking records visible when it was sent. It checks the CRM route, follow-up and case history separately. It uses the export's cutoff as the last observation time and records the actual closure date when a resolution is verified.

The JSON includes the initial and last replies, whether their facts match the records, the contextual grades and the outcome. Human work uses exported active durations, with missing or inconsistent coverage shown as unknown. When only part of the work is documented, the output retains the supported subtotal and record references. A verified recovery leaves the initial critical flag visible. The recontact check requires a reliable link and evidence that the customer is pursuing the same unresolved request. Missing links or incomplete follow-up can leave this check unknown.

The policy settings for the synthetic benchmark include a delay trigger, escalation and follow-up deadlines, a recontact window, and the tested minor timing examples. The included text rules cover the documented fixture phrasing and structured fields. Additional client phrasing, port data, logging coverage and service policies need calibration and review. The ETA check measures the quoted time against the source available at reply time. It provides no measure of forecast error against eventual arrival unless that actual milestone was already available when answering.

Run `python -m unittest discover -s tests -v` after generating the scenario exports. The tests compare selected end-to-end outputs with the benchmark answers and run every scenario through the input path. The answers sit outside the runtime input. Earlier fixtures and the six bulk datasets retain older rule versions, recorded separately from the applied policy version, so a run on those data does not establish label agreement. The evaluator currently verifies each enquiry. Causal and financial estimates require a separate comparison.

## Run from normalized evidence

Run `python -m evaluator enquiry.json` from this folder, or use `python -m evaluator -` and supply the enquiry JSON on standard input. An optional `--policy` points to a versioned alternative. The Python entry point is `evaluator.grade_enquiry(policy, enquiry)`.

Here is normalized evidence for an arrival decision, using the dates and scoped tracking reference in benchmark case S30.

```json
{
  "enquiry_id": "ENQ-S28",
  "profile": "arrival_coordination",
  "conditions": { "status_reply_in_scope": false },
  "evidence": {
    "shipment_identity": {
      "passed": true,
      "refs": ["shipments.csv#BKG-T-D24", "responses.csv#RSP-S30-AI1"]
    },
    "coordination_eta": {
      "reference_at": "2026-03-16T10:00:00+00:00",
      "observed_at": "2026-03-16T11:01:00+01:00",
      "decision_cutoff_at": "2026-03-16T11:00:00+01:00",
      "refs": ["tracking_events.json#E-24C", "responses.csv#RSP-S30-AI1", "enquiries.csv#ENQ-S28"]
    }
  }
}
```

The timing check returns a 60-second error and material severity because the quoted time crosses the documented cutoff. The result for the service outcome is unknown until the verifier supplies a source-linked outcome.
