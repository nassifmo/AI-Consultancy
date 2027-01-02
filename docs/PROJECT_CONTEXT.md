# Project Context

**New here? Read [HANDOVER.md](HANDOVER.md) first.** It holds the current state and the next steps. This file keeps the history and the decisions log.

## Team
- Students: Bahaa Hamdan, Mohamad Nassif
- Advisor: Prof. Imad Moukadem (first meeting 22 Sept 2026, requested by Bahaa)

## Idea
A third-party system that independently identifies the economic value created by an AI integration,
including the specific contribution of the integrator's changes.

## Current scope
- Target: AI customer-service **agent** (may use RAG internally; RAG is not the scope by itself).
- Business workflow: **shipment-status and delay enquiries**
  (receive enquiry -> identify shipment -> check operational records -> respond or open exception case
  -> escalate if needed -> record follow-up and outcome).
- First intended pilot: CMA CGM (workflow, data access and internal systems NOT yet confirmed).
- Other reachable companies: touch, Alfa, Murex.
- Strategy: broad long-term mission, start with one workflow, pilot in Lebanon, expand by demand (GCC/MENA later).

## Method (agreed principles)
Pipeline: company records -> validate/link -> verify outcomes and KPIs -> comparison/attribution
-> economic value -> evidence-linked report.

Three contribution levels, each needing its own comparison:
1. Whole agent vs existing workflow
2. Integrator enhancement vs previous agent configuration
3. Individual components (retrieval, model, tools) via comparable configurations

Rules:
- Logs show participation, not causation.
- Time saved = released capacity, not cash savings unless expenditure actually changes.
- Non-monetizable quality improvements stay visible as separate outcomes.
- Missing evidence is reported as "unknown", never assumed.
- Simple before/after comparison is not sufficient for attribution.
- Component contributions interact; do not force them to sum to 100%.

Open questions:
- Exact data extraction, validation and transformation process (to be defined with the company).
- How contribution is split between parts and how KPIs are weighted.
- Service boundaries: where the process starts and ends, and what counts as successful completion.

Development without a partner: simulated testbed, records with known expected outcomes,
public datasets (WixQA inspected: 6,221 knowledge records; 2 repeated question pairs; 29 title-only articles).
A company pilot is an extension, not a prerequisite.

## Competitors (summary)
- Direct overlap: Workhelix Nucleus, Paid, ServiceNow AI Control Tower, IBM Apptio AI Value & ROI, Worklytics.
- Contract verification: OutcomeClear, Bona (overlap with outcome-based-contract channel idea).
- Tools/data sources: Eppo/Datadog Experiments, Microsoft Copilot Analytics, LangSmith, Arize Phoenix,
  Salesforce Agentforce, Intercom Fin, UiPath Insights.
- Positioning hypothesis (unproven): independent, workflow-specific estimate of what the agent added,
  including human corrections and follow-up, with less client preparation effort.
- Market gap: not yet validated (needs a real buyer, usable data, demonstrated improvement, willingness to pay).

## Report preferences
- Advisor wants a concise 5-10 page literature review showing our own judgment; he skims.
- Word, black and white, 12pt minimum, page-number-only footer, "we" voice, polite advisor questions.
- Research-question section is provisional and must be rewritten later.
- Latest deliverable: 3-page advisor brief with shipment-enquiry architecture (see `docs/ARCHITECTURE_PLAN.md`).

## Note
Start with `AGENTS.md` at the repository root (shared context for all agents). The Fall final report, its LaTeX
source, meeting minutes, defense deck and validation scripts are in `docs/reports/`, `docs/presentations/` and `validation/`.

## Decisions log
- 2026-12-24: Minimum company data is CRM records plus shipment tracking history with recorded times; everything else is optional. Individual salaries are never requested. See `docs/COMPANY_DATA_PROFILE.md`.
- 2026-12-26: Architecture first (plan in `docs/plans/2026-12-26_architecture_first.md`). One common core in `evaluator/` and one setup per field in `fields/`, kept in one branch as folders; each part is developed on a short branch and merged. Permanent branches per field were rejected because core fixes would have to be copied between them. Company limits come from a criteria document.
- 2026-12-26: Stage 2 (C1, C2) follows `docs/plans/2026-12-26_stage2_intake_and_verification.md`. Exports may carry `messages.csv`, every message of each conversation. It is optional and changes no result by itself.
- 2026-12-26: The sender of a reply is taken from the CRM account, then from a direct statement in that message, otherwise unknown. An unknown sender is never counted as "not AI" or "not human".
- 2026-12-26: Every intake review and report opens with the data level, what the data can and cannot show, and three questions for the company (tracking times, complete files, AI accounts). The company's list of AI accounts (`sender_accounts`) is used where files leave the sender unknown; a contradiction makes the sender unknown.
- 2026-12-26: Whole conversations are read with small questions, one AI call and one exact quote each, and checked by fixed rules (`evaluator/conversation_reader.py`). Disagreement goes to a person. Topics belong to the field setup. The 200 conversations for the final measurement were drawn first and stay out of every trial.
- 2026-12-26: Messages alone give their own results (`--conversations`): topics, handling, waiting time, customers who came back and promises, each with its unknown part. Truth and solution are "not checkable" there. A possible contradiction between two replies always goes to a person, because no rule can confirm it. An export may be approved with `messages.csv` and without `enquiries.csv`.
- 2026-12-26: The conversation reader is measured on 200 real public conversations that two people label separately (`validation/label_sheet.py`, `label_measure.py`). 60 are for improving it. The other 140 are used once, after it is frozen. The AI and the rules are compared on the same replies.
- 2026-12-26: Files in an unknown format get a drafted mapping. Known names come first, the local AI chooses only among columns that fit and only equal answers to two questions count, and code checks IDs, times and links. Approval waits until a person has answered every open question. The tool never decides who is an AI, a time zone or the day-month order.
- 2026-12-26: When the fixed rules and the AI read a different arrival time or status in the same reply, neither wins: that check is unknown, both readings are listed, and a person decides. An unsure AI, or rules that find nothing, is no disagreement.
- 2026-12-26: Stage 3 (C5, C6) follows `docs/plans/2026-12-26_stage3_value_and_recommendation.md`. The AI links prices, names causes and orders options; code fills in every number and checks every reason; only tested options are ranked.
- 2026-12-26: The container fix came first in stage 3, because most failures in the demo were false and must not get a price. A reply that names only the booking is checked against the requested container. A booking has a status only when all its containers share it, otherwise it is unknown. The Fall figures stay as the Fall record.
- 2026-12-26: What can be priced is a fixed list of nine quantities (`evaluator/quantities.py`), each with a low and a high end. One consequence sits on one line: a late escalation, a repeat contact or an unsolved enquiry counts only when the enquiry has no earlier failure. A delay known only after the first reply is a possible late escalation until the company decides.
- 2026-12-29: One command runs C1 to C6 (`--recommend`) and writes one page whose numbers open their enquiries and records. A person answers an open check with a fact, not a grade; the records win, the answer belongs to exact records, and the sheet does not name the group. Answers, confirmed causes and approved prices go into the next run with `--reviewed`. The store of decisions records what the company decides, bound to the exact result, whether it follows the proposal or not. The app shows the proven causes; its three older cause rules are removed (plan `docs/plans/2026-12-26_stage3_value_and_recommendation.md`, section 13).
- 2026-12-29: The ranking is built (`evaluator/ranking.py`), on Bahaa's side. The company writes weights and priorities in its criteria document. A difference counts only if the trial shows it and the company cares about that measure. For each pair the local AI picks the fact that matters most, five times, and code derives the order. This replaces the plan that the AI writes the order itself, because it made mechanical mistakes there. The first option must pass the limits, the reference check and the stated priorities, otherwise a person decides. Options that the trial cannot tell apart share a place.
- 2026-12-28: The coverage warnings of the report (Section 3, Component 4) are in code (`evaluator/coverage.py`), built on Bahaa's side because the ranking needs them. Every rate now has a second estimate among known results with its tipping point. A difference counts as supported when it holds however the unknown enquiries turned out, or when both estimates agree and the gap is within 5 points. If only the known results show it, a person judges. A warning keeps the decision gate for evidence open.
- 2026-12-27: The value of an alternative is a range from the worst to the best case (`evaluator/value.py`). We say "it saves" only when the worst case and the 95% interval both save. The difference of two proven costs is shown second, because a group can look cheaper when less could be checked. Only decision-grade comparisons are valued. A staff price that differs from the export's rate is a question to Finance.
- 2026-12-27: The cause of a failure comes from the run log, the records and the reply (`evaluator/causes.py`). It says where to look: the data, the agent, the staff process, or our own evaluator. A reply that repeats current data is never blamed on the agent. The local AI reads only what the rules leave open. A cause supports a proposed test only if it repeats and a person confirmed the same cases. Step 5 was built on Bahaa's side; who builds the ranking is open.
- 2026-12-27: Prices come from the company's own sentences in the criteria document (`evaluator/prices.py`). The AI only links a sentence to a quantity, asked twice. Fixed rules read the numbers. Doubt becomes a question to a person. Finance approves the exact document and sheet, and any change ends the approval. We never convert currencies and never use a person's pay.
- 2026-12-27: `docs/HANDOVER.md` added, so that a new person or agent can continue from the repository alone. It is updated with each step.
- 2026-12-26: Real data comes from a company or from public sets. We do not scrape shipping or tracking sites and never work around bot checks. A tracking page would also not show what was known when an old reply was sent. Airline messages with official US flight records are the first candidate for stage 5, and the records are not downloaded.
- 2026-12-26: Container-matching fix paused on branch `fix/container-matching` until stage 4. (Changed the same day, see above.)
- 2026-12-25: Test data can be exported in Salesforce form and converted back (`datagen/crm_export.py`, `pilot/salesforce.py`). Enquiry type and reply purpose are derived: fixed rules, then the local reader with a checked quote, then review. Phone cases are listed but not judged, because a call note is not a record of what the customer was told.
- 2026-12-24: Branches unified. Code and documents live on the default branch `claude/epic-einstein-wq4205`; `fyp-78-project-documents` is a frozen snapshot kept because the final report cites it.
- 2026-12-22: `AGENTS.md` added as the single shared context file for all coding agents; `CLAUDE.md` and `GEMINI.md` import it.
- 2026-12-08: Fall final report completed (`docs/reports/`). Mohamad Nassif is the analyst in the Spring held-out benchmark (T3); Bahaa Hamdan builds, seeds and labels the held-out set, kept hidden from the analyst. If the pilot company provides an analyst, they run the same protocol and both results are reported.
- 2026-12-08: Iteration I7 (ground-truth check: verified gain +8.9 vs true +0.7, coverage 72.7% vs 82.2%; seeded-defect recall 78.9%; 1.7 GiB output peak). Decided for T1: coverage gap beside every estimate with a flag above 5 points, known-outcome estimate with tipping-point check, flag arms above 10% unknown outcomes, cross-file content-defect checks, streamed output.
- 2026-12-01..08: Iteration I6. All AI on company data runs on a local LLM; hosted models only on synthetic or public data. C2 uses two-pass claim extraction (rules first, then the AI reader with verified verbatim quotes). C5 uses AI-drafted, Finance-approved formulas. C6: the AI diagnoses root causes and proposes the ranking with guardrails and five runs; a reference weighted ranking is only a check; the company decides.
- 2026-11-24: Meeting 7 (advisor reviewed the demo): plan next stages; keep common components for every field apart from the per-field setup (data dictionary, criteria document, service rules, rates); improve the architecture from development results (iteration I4).
- 2026-12-02: Review fixes for Components 4–6. Comparison, finance and decision use the same enquiries: the comparison record's `population_ids`. A record without them cannot support finance or pass the decision gate. Differences are always candidate minus comparator by policy name, so save and reopen give the same result. Rosters must cover the declared enrolment window. Reversals must match the original's payer, currency and enquiries. One decision engine suggests actions; the older panel shows failure evidence only. Critical failures count at any reply. Session state is keyed by run.
- 2026-12-02: Review fixes for Components 1–3. The intake preview keeps enquiries whose required case never opened in the case-handling population, using the evaluator's escalation window; a status enquiry whose threshold was crossed only after its first reply is flagged as depending on that reply's review. Uploads accept every file the evaluator loads. A reply over the 6,000-character reader cap is read up to the last sentence or clause boundary outside a quotation; only claims quoted inside the read part count, the read and unread character ranges are recorded, and the reply stays in review. Hosted readers accept an exact prefix of a reviewed reply and nothing else. KPI exports list numerator, assessable-denominator and unknown IDs separately, from the rows each calculation uses.
- 2026-12-02: First implementation plan closeout verifies the original intake at use, records per-reply and metric evidence, and verifies synthetic inputs before hosted tests. See the [closeout report](../TEST_REPORT.md#first-implementation-plan-closeout-2-december-2026). Hosted preflight and live testing have separate recorded results. Carrier validation remains pending.
- 2026-11: Scope set to AI customer-service agent; workflow = shipment-status/delay enquiries; CMA CGM first pilot target.
- 2026-11-03: Workflow and architecture plan concluded (see `docs/ARCHITECTURE_PLAN.md`); stack Python/SQLite/FastAPI/Streamlit.
- 2026-11: Build and prove the evaluator on synthetic/simulated data first, then apply to real company data (CMA CGM or others).
- 2026-11: Rule boundaries proposed (delay strictly > 24h; ETA tolerance, escalation, follow-up and repeat windows inclusive); pending team confirmation. See `docs/SCENARIO_REVIEW.md`.
- 2026-11: Test datasets defined (dev 3-arm, damaged, null_effect, confounded, staged, heldout template). dev sized so the planted integrator effect is detectable (~2,500 enquiries/arm). Rollout datasets carry true causal effects from counterfactual runs.
- 2026-11: Roles for this stage: Mohamad Nassif generates the data (datagen/) and hands it off; Bahaa Hamdan builds the evaluator. Bahaa reviews the scenario library; Mohamad creates the private heldout set and delivers exports only. Hand-off guide: `docs/DATA_HANDOFF.md`.
- 2026-11-29: Attribution, finance and decision review implemented (comparison-1.0, finance-1.0, decision-1.0). A comparison is decision grade only with a manifest-declared concurrent randomization and a reconciled allocation roster; finance packages and decisions bind to the run bundle and comparison ID; suggested actions need recorded human review in a local, git-ignored store and never change a deployment. Hosted decision assistance is off by default and synthetic-only.

- 2026-12-29: A missing amount is never guessed, but the records can limit it: a staff record by its reported time and its start and end, a doubtful later contact by its recorded time, AI use by the whole bill of the period if that bill is complete. Without such a limit the high end stays open, and the result names how large the missing staff time would have to be to change it. Reason: one missing record kept clear results open in up to 17 of 20 invented trials.
- 2026-12-29: Conclusions are measured on many invented companies with a planted answer (`validation/whole_system.py`), not on one dataset, and costs are calculated a second time by independent code (`validation/recalculate.py`). A change to C2 to C6 is judged on new seeds.
- 2026-12-30: The whole system is also measured on files that look like a company's (`validation/company_files.py`): CRM shape, varied replies in three languages, no helper column, read by the local AI. The results are written down before any fix (stage 4 plan, section 7). Reason: our tidy test data hid the largest weakness.
- 2026-12-30: A contact that we cannot judge (a phone call, an unclear topic) stays in the converted export with the type `not_judged`. It gets no verdict, but its staff time, its AI use and the fact that the customer came back count. Reason: without it, costs per enquiry were wrong and repeated contacts were lost.
- 2026-12-30: The limit of 500 reads applies to hosted readers only, because it protects a budget. A local read costs time, not money.
- 2026-12-30: The new order of stage 4 is approved (plan, section 8).
- 2026-12-30: The local AI reads each sentence of a reply with short separate questions (`evaluator/sentence_reader.py`), and a statement counts only if two answers agree. This replaces our lists of English words as proof, so any wording in English, French or Arabic can count. An exact word for another status still blocks a reading, because the model sometimes calls "unloaded" an arrival, twice in a row. Code hides references, places and times behind roles before the AI sees them, and code alone reads the digits of a time (`evaluator/stated_times.py`).
- 2026-12-30: A stated fact that no check settled keeps the enquiry unknown, also when all other checks pass. Reason: 120 of 216 "solved" enquiries held such a fact.
- 2026-12-30: A past event in a reply is compared with the record of that event, not with the present status. If a later step is recorded but this one is not, the check is unknown, not wrong.
- 2026-12-30: The company states in its criteria document whether 03/04 means 3 April or March 4 (`day_first`) and which other names its places have in messages (`also`). Without the first answer such a date stays unknown.
- 2027-01-01: The university funds $150 of credits for hosted models, and we buy them at OpenRouter: one account reaches Claude, GPT and larger open models, and a larger open model could later run on our own or a company's machine. Invented or public data only; the rule for company data does not change.
- 2027-01-01: We stop improving what a stronger model is expected to do (question wording, missed or misread statuses, causes left open, price conditions in unusual words, speed). Reason: of the 626 enquiries still open, a reader without mistakes settles 130, our own rule for dates without an hour 265, and 231 stay open. The expectation has written marks and is measured once before we rely on it (stage 4 plan, section 10).
- 2027-01-01: A date without an hour counts as the whole day, from midnight to midnight, so its error has a low and a high end. A limit inside the day stays open. Reason: 265 of 626 open enquiries gave only a date, and no model can add the hour.
- 2027-01-01: The company states in its criteria document whether such a date means the day at the port or in UTC (`dates_in`). Without the answer, a date is right or wrong only if both give the same result.
- 2027-01-01: The company states from how many hours on a wrong arrival time makes a reply a failed one (`eta_failed_after_hours`). Empty means not stated, and the result stays unknown. Reason: 86 open enquiries in four invented companies waited only for this answer, and we must not choose the number for the company. Our answer key counts every wrong time as a failure, so it cannot tell us the right limit.
- 2027-01-01: The company explains the words of its case records in its criteria document (`cases`: passed on, solved, not solved). An unexplained word keeps the check open, also as proof that a case was never passed on. Reason: "closed" also stands for cases that ended because the customer could not be reached.
- 2027-01-01: An enquiry is done with its last right answer and its last closed case. A delay recorded later asks for no escalation of this enquiry. Reason: about 50 rightly answered enquiries waited for a case that nobody had a reason to open.
- 2027-01-01: A contact that is missing from the list of groups and may follow up on an earlier enquiry of the same customer no longer blocks the comparison. It adds possible, never proven, amounts to each enquiry that it may belong to. It still blocks if it had its own assignment, if it has no earlier enquiry, or if there are so many that the planned split could be wrong.
- 2027-01-01: A reply that only asks the customer for something states nothing and has no possible price. It needs the fixed rules to see no fact in it, and two answers of the local AI for each sentence.
- 2027-01-01: An enquiry counts as solved only if the customer did not ask for the same thing again inside seven days, also when a later reply was right (`evaluator/asked_again.py`). This is the definition of the Fall report (Chapter 3); the code used to keep such an enquiry as solved. If nobody can judge a later contact, the enquiry is unknown, not solved.
- 2027-01-01: Asking the same again counts if the records held nothing new since the answer, because then the answer did not settle the request. After news the company decides (`repeat_counts_after_news`); empty means not stated, and the result stays unknown. This refines the agreement of 16 November, which left such a contact open.
- 2027-01-01: Whether two messages ask for the same thing is read by the local AI next to the word rules. It needs two separate answers that agree. It may not contradict the rules, and it may not deny a request that the topic label of the contact names.
- 2027-01-02: The company says once whether a number with one typing mistake may be read as the only shipment of that customer that fits (`mistyped_numbers`). The rule never applies to the number of another customer or to an incomplete shipment file, and a number that we read never proves that a reply is about the wrong shipment. Empty means not stated: the possible shipment is only a hint for a person.
- 2027-01-02: If the containers of a booking are in different states, the company says which one gives its status (`status_if_units_differ`: newest event, or container furthest behind). There is no default, because the wrong choice turned 83 right replies of our invented companies into failures.
- 2027-01-02: Who asks about a booking asks about each of its containers, so a later question about one of them is the same request. For the other order the company decides (`unit_then_whole_is_repeat`).
- 2027-01-02: A reply about another shipment of the same customer than their number says still counts as failed. Because no record shows who was wrong, a person is asked which shipment was meant (`meant_item`).
- 2027-01-02: Five measures are compared at once, so one of them differs by chance more often than a single one. As the report says, the company names one main measure before the results (`outcome`). It keeps the 95% interval, and each of the four others needs 98.75%. The saving in money is judged on its own. A decision that rests on another measure than the main one stays open.
- 2027-01-02: One connection (`evaluator/openrouter.py`) gives every reader a hosted model. It refuses all data that is not one of our reviewed synthetic sets, and every criteria document that is not our example, in code and not by a label. A limit in dollars is reserved before each question, a key without its own limit is refused, and every answer is kept. Company data stays with the local model.
- 2027-01-02: Files without groups give a page about today's handling as a whole. All enquiries form one group, nothing is attributed to the AI agent, and the next step is to send new enquiries at random to the agent or to staff. This is the first page of a pilot with the minimum data.
- 2027-01-02: Bahaa asked to finish the remaining steps without stopping for approvals, and allowed merging our own pull requests once their checks pass. The next phase uses hosted frontier models through an API key, on invented or public data only.
- 2027-01-02: No step can have happened at a time after the message was sent. If the AI reads "our system shows arrival on 30 January" of 1 January as "has arrived", code refuses it: the sentence announces an arrival, and only its date is checked. Code checks each answer of the AI against what it can read itself.
- 2027-01-02: If staff answer about another shipment of the customer after an answer about the one that the customer named, the result is unknown and a person is asked which was meant. Two answers of the company contradict each other, and no record says which is right. The first or only answer about another shipment still fails, and so does a second answer of an AI agent.
- 2027-01-02: A recorded later step of a container at the destination proves the arrival, so a delay that is over asks for no escalation although the arrival itself was recorded late. A message of staff in an open case counts as the last answer if it states a status, an action or a time, in any wording.
- 2027-01-02: The first table of the page shows the saving from the worst to the best case. The worst case alone read like the result.
- 2027-01-02: Final test of stage 4 with frozen code, two new invented companies and wordings that nobody had used: 75% of 1,414 verdicts right, 15% unknown, 95 false alarms, 116 of 171 failures found. After four fixes 81%, 14%, 28 and 112, no longer a fair test. A reader without mistakes reaches 91%.
- 2027-01-02: A range covers unknown results and not wrong ones. In the fair test the true share of solved enquiries lay above our range in both companies. The page says so. Proposed next piece: a person checks a random sample of settled enquiries, and the share of wrong ones goes beside the range.
- 2027-01-02: The questions for a company are ordered by what each answer settles (`validation/company_answers.py`). Seven short answers settle more of our test enquiries than a reader without mistakes would.
- 2027-01-02: Proposal for stage 5, for the team to confirm: no airline messages with US flight records now, because they hold only final times and not what was known when a reply was sent. What is missing is a better model, a company's answers, labelled conversations and a pilot.

## Evaluator and pilot demonstration (19 November 2026)

The local application can import and check shipment records, trace findings to individual enquiries,
compare handling policies, and propose a next step based on service evidence and costs. See the
[quick start](../README.md), [test report](../TEST_REPORT.md) and the [pilot scope](../pilot_prospect/PILOT_ONE_PAGER.html).
The demonstration uses synthetic records. Company access, held-out verification and company impact
remain unconfirmed. The first proposed pilot is a read-only feasibility check with a support owner and data contact.

## Agent replay and pilot economics (21 November 2026)

The [replay guide](REPLAY_QUICKSTART.md) covers a local rehearsal and an opt-in
live comparison of two model configurations on synthetic shipments. The
[readiness walkthrough](READINESS_WALKTHROUGH.md) explains how to review the
output before increasing the run size. The [pilot economics contract](PILOT_ECONOMICS_CONTRACT.md)
sets out the reconciled service and financial inputs needed to assess a company
deployment. Offline tests do not establish live model performance or company ROI.

## Customer reply verification and pilot review (25 November 2026)

The evaluator checks the customer's sent reply against tracking evidence available
at send time. An optional local model reads the request and reply. The evaluator
checks extracted claims against the records and reports a confirmed omission,
handoff and recovery separately. See the [grading guide](../EVALUATOR_GRADING.md)
and the [pilot validation plan](../pilot_prospect/INTAKE_AND_VALIDATION.md).

Bahaa requested that completed repository edits be checked and pushed to the
existing default branch as part of the same task.

## Intake, verification and provider release (29 November 2026)

Implemented Bahaa's implementation handoff: reliable and auditable intake (version 2
approvals with a source audit), clause-grounded reply verification with actor and deadline
states, interpretable KPI definitions with a descriptive operations view and company QA
comparison, and opt-in OpenAI/Anthropic readers and replay. Live provider tests remain
pending until an authorized key and billable approval exist. See `TEST_REPORT.md`.


## Attribution, finance and decision review (29 November 2026)

Implemented the continuation handoff: validated comparison records with allocation diagnostics
and exact safety bounds, a tariff-matched cost ledger with versioned finance packages, and
deterministic decision gates with a local append-only review store. The Streamlit app shows the
chain "approved evidence → validated comparison → financial assessment → suggested action →
recorded human review" with explicit actions only. Live hosted assistance remains untested
until an authorized key and billable approval exist. See `TEST_REPORT.md`.

Follow-up (30 November 2026): the app now covers downstream records and the incident → expense →
credit trail, payer/provider/model cost filters, per-enquiry assignment timelines, a failed
allocation-check fixture, break-even sensitivity, finance review inputs, service-owner terms,
formal company approval references and reopening earlier decision versions.
