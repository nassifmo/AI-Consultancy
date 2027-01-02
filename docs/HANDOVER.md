# Handover: the whole project in one document

For a person or a coding agent who starts without our earlier conversations. Read `AGENTS.md` first (rules and file map), then this file, then the plan of the step you work on.

Last updated: 2 Jan 2027. All results are on **synthetic data** unless a line says otherwise.

**Contents:** 1 The idea · 2 How the evaluator works · 3 What happened so far · 4 Where we are now · 5 What comes next · 6 Designs that are already agreed · 7 What we learned from tests · 8 Known weak points · 9 Open questions · 10 How we work · 11 Tried and rejected · 12 Words we use

## 1. The idea

Companies pay for AI customer-service agents and cannot tell what the agent is worth. Dashboards come from the seller of the agent and count activity: tickets closed, time saved, messages sent. They do not check whether the replies were **true**, and they treat freed time as money.

We build an **independent evaluator** that answers four questions, with evidence for each:

1. Was each sent reply correct, given what the records showed **when it was sent**?
2. How does the agent do on the company's own measures, and how much is unknown?
3. Is a difference between two ways of working caused by the agent, or only observed?
4. What is it worth in money, and which option should the company consider next?

The company decides. The evaluator never changes a deployment.

**First field:** shipment-status and delay enquiries in container shipping. **Second, small field:** airline support. The common core must not know either of them, so that other fields can be added with a setup folder and a criteria document.

**People:** Bahaa Hamdan and Mohamad Nassif (students), Dr. Imad Moukadem (advisor), American University of Beirut, EECE 501/502, project 78.

**Company contact:** CMA CGM replied and is deciding on a pilot. The MSFEA Career Center helped identify further companies. Until a company agrees, we use generated data, plus public conversations to test reading only.

## 2. How the evaluator works

```
company files ─► C1 intake ─► C2 verification ─► C3 metrics ─► C4 comparison ─► C5 value ─► C6 recommendation ─► company decides
                 (approval)    (records at        (rates with    (valid or        (money,      (causes, limits,
                                send time)         bounds)        not, and why)    3 kinds)     ranking)
```

- **Lane A** values today's workflow. **Lane B** runs an alternative through the same checks and the same prices.
- **The pattern in every component:** AI reads and proposes, code checks and calculates, people approve.
- **Every number leads back** to enquiry IDs and source rows.

| Component | Main files | Try it |
|---|---|---|
| Field setups | `fields/base.py`, `fields/shipping/`, `fields/airline/` | the `field` entry of `export_metadata.json` selects one |
| Criteria document | `evaluator/company_criteria.py`, `fields/*/criteria.example.yaml` | `--criteria <file>` |
| C1 Intake | `pilot/` (mapping, approval, audit, Salesforce converter, first mapping of an unknown format), `evaluator/data_level.py`, `evaluator/input_quality.py` | `python -m pilot --help` |
| C2 Verification | `evaluator/verification.py`, `replies.py`, `tracking.py`, `claim_reader.py`, `sentence_reader.py` (short questions about one sentence), `stated_times.py` (reads dates and clock times), `claim_checks.py`, `eta_claims.py`, `casework.py`, `senders.py` | `python -m evaluator --exports <folder>/exports --analyze` |
| C2 Whole conversations | `evaluator/conversations.py`, `conversation_reader.py`, `conversation_rules.py`, `conversation_results.py` | `--conversations --ollama-model qwen2.5:7b-instruct` |
| C3 Metrics | `evaluator/metrics.py`, `cohorts.py` | part of `--analyze` |
| C4 Comparison | `evaluator/comparisons.py`, `attribution.py`, `coverage.py` (warnings when missing records can explain a difference), `replay/` | part of `--analyze`; `docs/REPLAY_QUICKSTART.md` |
| C5 Value | `evaluator/economics.py` (cost ledger), `finance_package.py`, `quantities.py` (what is counted), `prices.py` and `price_text.py` (approved prices), `value.py` (cost of a workflow, value of an alternative) | `python -m evaluator.quantities <run folder>`; `python -m evaluator.prices --help`; `python -m evaluator.value --help` |
| C6 Recommendation | `evaluator/decisions.py` (ten gates), `decision_store.py`, `causes.py` and `cause_reader.py` (why handling failed), `ranking.py` and `ranking_reader.py` (which option to choose), `recommendation.py` (the app's comparison of one pair) | `python -m evaluator.causes --help`; `python -m evaluator.ranking --help`; `python -m evaluator.decisions --help` |
| **C1 to C6 in one command** | `evaluator/recommend.py`, `recommend_page.py` (the page and its records), `one_group.py` (files without groups: today's handling as a whole), `findings.py` (a person's answers to open checks) | `python -m evaluator --exports <folder>/exports --criteria <file> --recommend --today human_baseline --output-dir runs` |
| App | `app.py`, `intake_ui.py`, `ui_review.py` | `python -m streamlit run app.py --server.address 127.0.0.1` |
| Test data | `datagen/` (generator, 56 scenarios with 61 expected results, CRM-shaped export) | `python -m datagen.scenario_library --write` |

**Datasets.** `tiny` (48 enquiries, in the repository) for quick checks. `demo` (1,692 enquiries; staff, agent v1, agent v2) for the figures in this document. Both have a `ground_truth/` folder next to `exports/`: the evaluator must never read it, only scoring scripts may.

## 3. What happened so far

| When | What |
|---|---|
| Sep – Oct 2026 | Problem framing, research on performance measures, competitors and data sources |
| 3 Nov | Advisor confirmed the field (shipment status and delays) and reviewed the architecture |
| Nov | Generator, scenario library, replay of agents, first evaluator and app |
| 24 Nov | Advisor saw the demonstration. He asked us to plan the next stages, keep components common to all fields apart from each field's setup, and improve the architecture from results |
| 29 Nov – 8 Dec | Finance package, decision gates, review of AI roles and privacy, check against the generator's truth |
| 8 Dec | Fall final report (108 pages) and defense deck. **The report is the authoritative design** |
| 22 – 25 Dec | Shared context for agents; which data a company can realistically give; Salesforce-shaped data and converter |
| 26 Dec | Order changed to **architecture first**: build C1 to C6 end to end, test, then improve the weakest part. Stage 1 and stage 2 built and merged; stage 3 planned; its steps 1 and 2 built |
| 27 Dec | Stage 3, step 3 built: prices from the company's own sentences. Step 4 built: the cost of each workflow and the value of each alternative |
| 28 Dec | The coverage warnings of C4 built (three of the five I7 changes), because the ranking needs them |
| 29 Dec | The ranking of C6 built: limits, reference ranking, five checked AI runs. Then one command for C1 to C6, with a page, a way back for people's answers, and the stored decision |
| 29 Dec | Stage 3 finished with its measures: a second calculation of every cost, 140 datasets of seven invented companies with a known answer, and people who answer wrongly. One weakness found and fixed: missing amounts now get a limit from the records |
| 30 Dec | Stage 4, step 1: the whole system measured on files that look like a company's, read by the local AI. 83% of the enquiries stay unknown, mostly because our own checks refuse correct readings |
| 1 Jan 2027 | Stage 4, step 2: short questions to the local AI about each sentence, and no stated fact passes unchecked. Right verdicts on the same files: 212 before, 769 now; on two new companies 708 of 1,530. The university funds $150 of hosted credits (OpenRouter) |
| 1 Jan 2027 | Stage 4, step 3: a date without an hour counts as the whole day. Right verdicts: 977 of 1,461 and 940 of 1,530, no new false alarm |
| 1 Jan 2027 | Stage 4, step 3c: the company's limit for a wrong arrival time. Failures found in the two newer companies: 60 of 210 instead of 12 |
| 1 Jan 2027 | Stage 4, step 4: the company explains the words of its cases, and contacts without a group no longer block a comparison. Unknown in the two newer companies: 21% instead of 30%. Every option now has a value |
| 1 Jan 2027 | Stage 4, step 5: an enquiry is solved only if the customer did not ask for the same thing again. Failures found in the four companies: 195 of 326 instead of 104, without a new false alarm |
| 2 Jan 2027 | Stage 4, step 6: mistyped numbers and bookings with several containers, after the company's answer. Right verdicts in the four companies: 80% instead of 76% |
| 2 Jan 2027 | Stage 4, step 6b: one main measure, wider intervals for the others. False differences between identical agents: 3 of 100 trials instead of 13 |
| 2 Jan 2027 | Stage 4, step 3b: the connection to hosted models through OpenRouter, with a hard spending limit. Built and tested without a key, not run yet |
| 2 Jan 2027 | A first page from the minimum data (only CRM records and tracking). The whole command and every view of the app now run on files like a company's |
| 2 Jan 2027 | Stage 4, step 7: the final test on two invented companies with wordings that nobody had used, and 140 new datasets with a known answer. It showed four faults of our own, all fixed |

Dated decisions with their reasons are in `docs/PROJECT_CONTEXT.md` (Decisions log). Minutes of the advisor meetings are in `docs/reports/2026-12_final_report_latex/Minutes/`.

## 4. Where we are now

The plan has five stages (`docs/plans/2026-12-26_architecture_first.md`).

| Stage | State |
|---|---|
| **1. Core and setup** | Done. Shipping knowledge moved to `fields/shipping/`; an airline setup runs through the same core; the criteria document replaces fixed limits |
| **2. C1 and C2** | Built, 8 steps. **One thing is open:** two people must label 200 real conversations so that we can measure the reader (section 9) |
| **3. C5 and C6** | **Done, 8 steps.** C1 to C6 run end to end with one command, and the result is measured against known answers (section 14 of the plan). Plan: `docs/plans/2026-12-26_stage3_value_and_recommendation.md` |
| **4. Test the whole system** | **Done, except for the run with hosted models**, which waits for the OpenRouter key and the amount that may be spent. Steps 1 to 7 are built and measured, and the final test is section 19 of `docs/plans/2026-12-29_stage4_whole_system.md` |
| **5. Decide about data** | Proposed on 2 Jan 2027, for the team to confirm: no airline data now. What is missing is the model, answers of a company, and a pilot (section 19 of the same plan) |

Pull requests 13 to 19 (stage 3 plan, container rules, quantities, this document, prices, value, causes) were merged on 27 Dec 2026, and 20 to 22 (coverage warnings, ranking, one command) on 29 Dec 2026. Run `gh pr list` for the current state.

## 5. What comes next

### First: the comparison with hosted models (step 3b)

Everything is built and tested without a key. It needs two things from a person: the OpenRouter key in their own environment, and the amount that may be spent. The guide is `docs/HOSTED_MODELS.md`. The first run asks one small model 577 questions for 4 to 14 cents. Until the result is known, do not tune questions or prompts for the local model.

### Then

1. **Two people label the 200 public conversations** (section 9). Only then do we know how well real messages are read.
2. **The questions of section 9 go to CMA CGM**, or to any company that says yes. Many enquiries stay open only because a company has not told us its rule.
3. **A control sample.** A person checks a random sample of settled enquiries, and the share of wrong ones goes beside the range. No range covers wrong results today, and no model can replace this check. Write a short plan first.
4. **Spring T1:** the two open changes of iteration I7 (Mohamad).

### What stage 4 did

The plan with all results is `docs/plans/2026-12-29_stage4_whole_system.md`. The trials of stage 3 used our own column with the content of each reply, so they tested the calculation, not the reading. Stage 4 tests files like a company's, read by the local AI.

| Step | What | Right verdicts of the local AI | Section |
|---|---|---|---|
| 1 | First test on such files | 212 of 1,461 (15%) | 7 |
| 2 | Any wording in English, French or Arabic; no stated fact passes unchecked | 769 (53%), and 708 of 1,530 (46%) in two new companies | 9 |
| 3, 3c | A date without an hour is the whole day; the company says when a wrong time counts as failed | 977 (67%) and 940 (61%) | 11, 12 |
| 4 | The company explains the words of its cases; contacts without a group widen the result | 1,087 (74%) and 1,073 (70%) | 13 |
| 5 | Solved only if the customer did not ask the same again | 76% of 2,927 on new files with realistic later messages | 14 |
| 6 | Mistyped numbers, bookings with several containers | 2,341 of 2,927 (80%) | 15 |
| 6b | One main measure, wider intervals for the others | False differences between identical agents: 3 of 100 trials instead of 13 | 16 |
| 3b | Connection to hosted models, comparison, spending limit | Not run yet | 17 |
| | A first page from CRM records and tracking alone | Our rate within 1 point of the truth in four companies, within 2 in the two of step 7 | 18, 19 |
| 7 | **Final test: new companies, new wordings, frozen code** | 1,061 of 1,414 (75%). After four fixes 1,148 (81%), no longer a fair test | 19 |

- Use two scripts for every change. `validation/whole_system.py` is fast and tests the calculation. `validation/company_files.py` tests the reading: keep its `--readings` file, and a second run takes three minutes instead of three hours.
- Use new seeds for final figures. Used so far: 5000 to 5011, 7000 to 7019, 9001 to 9003, 17000 to 17039, 20000, 21000, 30000 to 30099, 40000, and 42000 to 42019.
- The wordings called `second` in `datagen/phrases/replies.json` and `followups.json` were read once, in step 7. Hosted models may be compared on them. Never tune on them. A later final test needs a third set, best written by somebody who does not know our rules.

### Spring 2027 (report Appendix B)

| Date | Milestone |
|---|---|
| 26 Jan | M1: shipment core frozen, hidden test set frozen |
| 23 Feb | M2: pilot go or no-go; benchmark against an analyst delivered |
| 23 Mar | M3: pilot (or synthetic fallback) findings; criteria to value works |
| 20 Apr | M4: transfer to new fields assessed |
| 4 May | M5: final release, report, defense |

Tasks T1 to T7 and their owners are in `AGENTS.md`, section 7. Our stage 3 is the early part of T5, and stage 1 the early part of T6.

**If a company says yes:** follow `docs/COMPANY_DATA_PROFILE.md` (what to ask for) and `PILOT_PREPARATION.md` (how to receive it). Ask the questions in section 9 before the first file.

## 6. Designs that are already agreed

These were decided with their reasons. Change one only with a new entry in the decisions log.

**C1 Intake**
- Minimum data: CRM records plus tracking history **with the time each update was recorded**. Everything else is optional.
- No silent correction. Every issue is listed with its source row, and approval belongs to the exact files (SHA-256).
- For an unknown format, known names come first, then the local AI chooses among columns that fit. A person answers every open question before approval.

**C2 Verification**
- Two passes: fixed rules first, then the AI reader for what the rules miss. Each AI claim needs a word-for-word quote, which code checks.
- The AI only reads. Verdicts come from rules and records.
- If rules and AI read a fact differently, neither wins: the check is unknown and a person decides.
- The AI gets short questions about one sentence. A statement counts only if two separate answers agree. References, places and times are hidden behind roles first, and code reads the digits of a time.
- Every status and time in a reply needs a settled check. One open sentence keeps the enquiry unknown.
- A past event is compared with its own record. A missing record of an earlier step is unknown, not wrong.
- The sender (AI or person) comes from the account, then from a direct statement in the message, otherwise unknown. A signature proves nothing.
- Asking for details, or moving to a private channel, is neither an answer nor a failure.
- A booking has a status only when all its containers share it.

**C3 and C4**
- Every rate carries its numerator, denominator, unknown count, bounds and enquiry IDs.
- A comparison counts as an estimate only with random assignment fixed before handling and matching group sizes. Before-and-after is descriptive.
- Beside every estimate stands the share of each group that we could check. Above 5 points apart, or above 10% unknown outcomes in one group, a warning appears and the decision waits, unless the difference holds however the unknown enquiries turned out.
- A second estimate uses only enquiries with a known result. Its **tipping point** says which rate the unknown ones would need for the difference to disappear. The company judges whether that rate is plausible; we set no threshold for it.

**C5 Value**
- Cost per enquiry = sum of (count × rate) / enquiries. A rate already expresses importance in money, so it is never multiplied by a weight.
- Arrival-time cost counts only the hours beyond the tolerance. Example: 10 hours off with 6 hours allowed counts 4 hours.
- One consequence sits on one line.
- Three kinds of money stay apart: **cash**, **freed staff time**, **estimated value**. An option is robust if it still wins with half of the estimated value.
- No price for something? Then we show the break-even: how much it must be worth for the option to pay off.

- A missing amount is never guessed, but the records can limit it: a staff record by its times, AI use by the whole bill. Without any limit the high end stays open, and the page says how large the missing staff time would have to be to change the result.

**C6 Recommendation**
- Order: evidence, causes, limits, ranking, stability, decision by the company.
- Rules find the known causes and separate a data problem from a model problem. The AI reads the rest and must cite enquiry IDs. A person confirms a cause that repeats.
- An option over a limit is never ranked, whatever it saves.
- The AI proposes the ranking in five runs (temperature 0.7, seeds 1 to 5, changing order). For each pair it picks the fact that matters most to the company, and code derives the order. If the winner changes, the result is "too close to call" and we propose a targeted retest.
- The weighted reference ranking is only a check. Where the AI differs, it must name the stated priority behind it.
- A difference counts for the order only if the trial shows it **and** the company gave that measure a weight or a priority. Other shown differences are listed beside it.
- The first option may not go against the first stated priority that separates it from another option.
- A person answers an open check with a fact, not a grade. The answer only fills what the records leave open, belongs to exact records, and names who gave it and where they looked. The sheet does not name the group.
- The company's decision is stored with the exact result, whether it follows the proposal or not.

**Privacy**
- Company data is read only by a local model on our machines (Ollama, `qwen2.5:7b-instruct`). Hosted models see synthetic or public data only. Hosted models are reached through OpenRouter (`evaluator/openrouter.py`), which refuses all other data in code; the key stays in the environment of the person who runs the test.

## 7. What we learned from tests

| Finding | Numbers | Consequence |
|---|---|---|
| The AI judges well what matters, but makes mechanical mistakes | Ranking, while the AI wrote the order itself: often the right facts, but the wrong letter or a reversed order; 5 of 8 cases right. Now: 15 of 16 unseen cases right, no wrong winner | Ask the AI only for the judgement. Code derives the rest |
| Uneven unknowns can create a false gain | Fall: +8.9 points measured, +0.7 true. After the container rules: +3.4, interval −1.3 to 8.0 | Built 28 Dec: the gap, a second estimate and its tipping point stand beside every estimate |
| Two estimates of one difference can point in opposite directions | Demo: agent v1 verified +3.8 points, among known results −0.8. The gap is 4.8 points, just below the limit | A difference counts as supported only if both estimates agree |
| Most failures in the demo were false | False failures fell from 112 to 18 and unknowns from 311 to 122 with the container rules | Failures must be right before they get a price |
| Small questions work better than one big one | Exact quotes: 23 of 24 against 31 of 39 | One AI call answers one thing |
| The local model misses or doubts complaints without a question | About a third of customer messages in longer talks went to review (target: 25%) | Tune on the 60 labelled conversations |
| Real messages rarely say who wrote them | 18 statements in 129,330 company messages | Ask the company which accounts are AI |
| Wording rules alone are weak on real text | They settle 29% of 14,798 real first messages | Rules and AI together, the rest to a person |
| The AI can link price sentences if it may only choose, twice, and code reads the numbers | 61 invented sentences: 0 wrong, 28 of 39 prices complete, the rest asked | A person answers the rest; Finance sees every sentence |
| The difference of two proven costs is not a proven saving | Demo with example prices: agent v2 seems to save $0.15 per enquiry and truly costs $1.13 more, because fewer of its errors could be proven | We value the range, and say "not settled" when open checks or chance can turn it |
| Few open checks hold most of the range | 64 of 1,108 enquiries. Settling them would settle agent v1 | A person reviews that list first |
| A person's answers settle most of what is open | Demo, with the truth as the person: 94 answers, 77 of 80 open results right, none of the settled ones changed. Agent v1 then clearly costs more | Review the open checks before collecting more data |
| Measuring the parts is not running the product | On files like a company's, `--recommend` stopped with an error for all four invented companies, and one view of the app stopped without groups. Our measurements call the parts directly and never showed it | Every test of realistic files also runs the whole command and opens every view (`tests/test_company_like_run.py`) |
| The minimum data already gives a useful first page | Four companies, only CRM records and tracking, no groups: the true share of solved enquiries lies within 1 point of our rate, and inside its range | Start a pilot with level 1 |
| Only a test of the whole chain finds errors between its parts | The merged ranking failed on the first real confirmed cause; its own tests had used invented rows | Test each step on the real output of the step before |
| The run log explains most failures of an agent | Planted faults: 1,520 of 1,525 causes right, 1 wrong, 4 open. The generator's logs are tidy | Rules find the cause; the AI reads only the rest |
| The AI compares even when there is nothing to compare | First unseen texts: 5 of 31 answers wrong. After a smaller first question: 0 of 18 on a second unseen set, 12 more left open than needed | Ask first whether the text holds exactly one value |
| One missing record could keep a clear result open | 7 companies, 20 trials each: a clearly better agent was recognised in 14 of 20 trials, a clearly worse one in 9. With limits from the records: 20 and 20. No wrong conclusion before or after | Limit what is missing instead of giving up, and test on many datasets, not one |
| People's answers help even with mistakes | Demo company, 20 trials: a real difference of $6 found in 2 trials without answers, in 20 with 11% or 25% wrong answers. For a small difference, 25% wrong answers gave 1 wrong conclusion in 20 | A second person answers a sample |
| Several measures at once find false differences | 100 trials with two identical agents: the page named a false difference in 13 of them | The company names one main measure. The others need a 98.75% interval: 3 of 100 trials are left (step 6b) |
| Hand-written cases find what generated data cannot | They showed two wrong cause rules after 217 of 221 generated failures were right | Test on both |
| Tidy test data hid the largest weakness | The same system: 1,151 of 1,461 right verdicts with our own column, 212 on files like a company's | Test on files as a company would send them, before building more |
| A right verdict can rest on nothing | 120 of 216 "solved" enquiries held a stated fact that no check settled. Totals looked better with the AI than with a reader without mistakes, and that led us to it | Count what was never checked, not only what was wrong |
| What was known then and what we know now are two questions | To judge a reply, only the records at that moment count. To decide what two messages were about, everything known later counts too. Mixing them hid 13 of 188 repeats | Choose the moment for each question on purpose |
| A better model is not the largest lever | Of 626 enquiries still open, a reader without mistakes settles 130, a rule for dates without an hour 265, and 231 stay open | Build what no model can do; measure the model once |
| Short questions about one sentence, asked twice, rarely go wrong | Generated replies of two new companies: 6 of 1,627 statuses (all Arabic) and 0 of 1,111 exact times wrong. Hand-written test sentences, read once: 5 of 104 wrong, 31 open | Two equal answers, and code reads the digits |
| New companies change some conclusions | A better model would remove 9 of 16 false alarms in the companies that we built on, and only 2 of 16 in two new ones | Use new seeds before writing down a cause |
| A range covers unknown results, not wrong ones | Final test, frozen code: the true share of solved enquiries was 90.1% and 85.8%, our ranges ended at 85.0% and 81.9%, because false alarms pull the whole range down | The page says so beside its table. Next: people check a random sample of settled enquiries |
| A date can prove the AI wrong | The local AI read "our system shows arrival on 30 January", sent on 1 January, as "has arrived": 55 of 95 false alarms in the two new companies. Code now refuses a past event with a future date. In the four earlier companies this alone gives 64 more right verdicts and no new false alarm | Let code check every answer of the AI against what it can read itself |
| Short answers of the company settle more than a better model | Four invented companies, 2,960 enquiries: without seven answers 445 more are unknown and we find 98 of 326 failures instead of 218. A reader without mistakes would settle 320 more than the local AI | Ask these questions in the first meeting (`validation/company_answers.py`) |
| Most failures that count as solved are a question of definition | 49 in four companies: 34 are shown by another measure (19 wrong first answers, 15 delays passed on late), 11 are in no record, 4 have other causes | Ask the company what counts as solved (question 14) |
| Two answers of the company can contradict each other | Staff answer about another shipment of the customer after the AI answered about the one that the customer named. In the demo we called 12 of these failed, and all 12 were solved | Unknown until a person says which one was meant |
| A missing answer of the company can hide more than a missing model | 48 of 210 failures wait only for the limit from which a wrong arrival time counts as failed | Ask for the company's rules before improving the reading |
| Unknown file formats can be mapped | A German format kept aside: 61 of 65 columns right, 0 wrong, 4 left open | Questions to a person instead of guesses |

Details and more numbers: section 6 of `AGENTS.md`, `docs/CRM_DATA_MODEL.md`, and the result sections of each plan in `docs/plans/`.

## 8. Known weak points

Listed by where we expect to fix them.

| Weak point | Size | Planned |
|---|---|---|
| Repeat contacts that are missed | 25 of 188 in four companies: 12 name another shipment or none, 13 stay open, mostly because the two messages could not be compared. In the demo no first message has a text, so 60 more enquiries stay unknown, two groups pass the limit of 10%, and a coverage warning appears | A stronger model (step 3b) |
| **Wrong results are in no range** | In the final test the true share of solved enquiries lay above our range in both companies, after the fixes in one of them by half a point | A control sample checked by people (section 5), a stronger model |
| We do not know how often real people answer the open checks wrongly, and the range does not contain their mistakes | Simulated, two companies: 11% wrong gave no wrong conclusion in 80 results; 25% gave 1 | Stage 4: a second person on a sample |
| "Solved" is still a little too optimistic | 49 of 326 failures count as solved in four companies, 23 of 171 in the two new ones. About two thirds and one half of them show under another measure: the first answer was wrong, or a delay was passed on late | Question 14 to the company |
| **Many failures are not found** | 218 of 326 found in four companies, 112 of 171 in the two new ones. A reader without mistakes finds 225 and 113, so a better model alone does not change this | Answers of the company, people's answers |
| The words of a case do not show whether it was passed on, or how it ended | Settled once the company explains its words (stage 4, step 4). If all its cases just end with "closed", some unsolved ones count as solved | A question to the company (section 9) |
| The local AI leaves statuses open | 140 of 1,484 statuses in the final test, and in French 73 of 215, and 31 of 104 hand-written sentences | A stronger model (stage 4, step 3b). Not by tuning |
| In Arabic, "has left the terminal" or "the port" is read as arrived or unloaded | In the final test 65 of 229 Arabic statuses were misread, mostly as "has arrived". The rule on dates catches most of them | A stronger model (step 3b) |
| Customers give another booking number than the shipment they mean | 9 of the 28 false alarms that are left in the final test | No record shows it. A person can correct it in the sheet of open checks (`meant_item`) |
| The rule on mistyped numbers needs a complete shipment file | If a shipment is missing without notice, 5% of its numbers would be read as another shipment of the customer (our numbers are consecutive, real ones less so) | Advice to the company: say yes only if the file is complete |
| The range of a value is too wide for a decision | 17 to 25 dollars per enquiry in four companies and 41 to 51 in the final test, where true differences are 1 to 17. 13 to 16 dollars for a reader without mistakes | A stronger model (step 3b), people's answers |
| The invented companies come from one generator | Tidy logs, simple customers | Stage 5, a pilot |
| "Not solved" is the least reliable line | Of 19 proven, 7 really failed; 9 were solved after the 7 days | Read with care; stage 4 |
| "Gives an answer" rests on the AI alone | No wording rule can confirm it | Stage 2 labels |
| Sarcasm is misread | Seen in the trial | Stage 2 labels |
| Memory while writing large outputs | 1.7 GiB peak, target 1 GiB | T1, Mohamad |
| Defects that sit across files | 78.9% found, target 99% | T1, Mohamad |
| Price conditions in unusual words, such as "on Fridays" | Not noticed; Finance sees the sentence | A stronger model (step 3b) |
| A tool that gives the status of the whole booking when one container was asked about | Reported as "old data": 1 of 1,525 planted failures | Stage 4, if a company's logs show it |
| The AI leaves many conversations open when it looks for a cause | 10 of 18 answerable ones in the second unseen set | A stronger model (step 3b) |
| App screens | Causes are shown. No screen for conversation results, criteria document, quantities, prices, value or ranking; the page of `--recommend` shows them | After stage 3 |
| The airline setup | Status and arrival only; not tested on real messages; no departure estimates | T6 |

## 9. Open questions

**For a company** (ready to send, ordered by how much each answer settles: `docs/COMPANY_DATA_PROFILE.md`, section 6)
1. Do you keep past tracking updates with the time each was recorded, or only the latest status?
2. Which accounts belong to the AI agent?
3. Can you send the complete container list of each booking?
4. If a delay becomes known only after the first reply, must the agent still escalate it? Until we know, it counts only as "possible" while the enquiry is still being handled, and not at all once it was answered rightly and has no open case.
5. What does each kind of error cost you, and who in Finance can approve those numbers?
6. How do your messages write 03/04: 3 April or March 4? Which other names do your ports have in messages, in every language?
7. When a message gives a date without an hour, is it the day at the port or the day in UTC?
8. From how many hours on does a wrong arrival time count as a failed answer?
9. Which words in your case records mean "passed on to the team that solves it", "ended, and the request was settled" and "ended without a solution"?
10. A customer got a right answer. Then the shipment had news, and the customer asks the same again. Does this count as asking again?
11. A customer's number names none of their shipments and is one typing mistake away from exactly one of them. May we read it as that one? Is your shipment file complete?
12. The containers of a booking are in different states. Is the status of the booking that of the newest event, or of the container furthest behind?
13. A customer asks about one container, and later the same about the whole booking. Does this count as asking again?
14. The first answer was wrong and a later one was right, or a delay was passed on too late. Is this enquiry solved? Today we count it as solved, and its own measure shows the mistake.

**For the team**
1. Bahaa and Mohamad label the conversations **separately**, first the 60 for improving, then the 140 for the final test. The pages hold real public messages, so they stay on our machines and outside this repository. Order of work: `docs/plans/2026-12-26_stage2_intake_and_verification.md`, section 15.
2. Tell Mohamad that steps 5 to 7 of stage 3 and the C4 coverage warnings are built on Bahaa's side. In the Spring plan they are Mohamad's. The two other I7 changes stay with Mohamad.
3. Report Section 5.4 says that Agent v1 "picked the wrong container". The accurate wording is "answered about a different shipment" (`docs/plans/2026-12-26_container_matching.md`, section 7). Do we correct it?
4. The demo data says $20 per staff hour and the report's example $30. Both are illustrative. Finance of a real company decides.

## 10. How we work

1. **Plan, approve, build, review.** Write a short plan for a stage or component in `docs/plans/`, wait for approval, then build one step per pull request. Say what each step must show before it counts as done.
2. **Architecture before details.** Name the component a task belongs to. No new shipping rule until the whole system runs, unless a test is wrong without it. Use the AI for meaning, not more word lists.
3. **Old results must not move by accident.** Before and after a change, run the scenarios and the `tiny`, `demo` and CRM sets and compare the result files. We compare 119 files. Exports without a new optional file must give identical results. Explain each intended change.
4. **Measure against the truth** with a separate scoring script. Report misses and false alarms too.
5. **Report honestly.** State what was tested, on which data, and what stays unknown. Synthetic results are never called real performance.
6. **Reserved data.** Do not open the 200 conversations drawn for labelling in trials (`validation/label_sample.py` gives their IDs), and never the T3 hidden set when working for Mohamad.
7. **Public data** stays on our machines. No rows in this repository, no scraping of shipping or tracking sites, no way around bot checks.
8. **Tests.** The full suite has 1,918 tests (2 Jan 2027). Split over ten processes it takes two to six minutes on our laptop; in one process it is much slower. On battery and with little free memory the app tests can miss their time limits; run those files again alone before looking for a fault. While working, run the tests of the files you touch, and the full suite before a pull request.
9. **Git.** One branch per task, pull request into the default branch or on top of the previous step. Merging is a team decision, not an agent's. Commits and pull requests carry the student's account only, without tool signatures or co-author lines.
10. **Ask first** before downloads, installs, merges, spending on hosted models, or anything sent to a company.

**Traps that cost us time**
- The evaluator refuses changed exports: edited test data needs an approval. In tests use `reviewed_fixture()` from `tests/reviewed_fixture.py`, and name the folder `exports`.
- Reviewed fixtures are matched by SHA-256. A changed line ending breaks them.
- `docs/DATA_DICTIONARY.md` is generated. Edit the YAML.
- On Windows set `PYTHONUTF8=1`, because messages contain Arabic and French.
- The local model needs about 5 GB of GPU memory. Run one job at a time.
- `tests/test_field_setups.py` fails if shipping words appear in the checking core. Put them in `fields/shipping/`.

## 11. Tried and rejected

| Idea | Why not |
|---|---|
| One permanent branch per field | Each core fix would have to be copied. Fields are folders in one branch |
| Asking companies for salaries | Personal and confidential. One average cost per hour is enough |
| Scraping tracking sites for real data | We respect terms of use and bot checks. A tracking page would also not show what was known when an old reply was sent |
| Judging replies with an AI | Not repeatable and not traceable. The AI reads, rules decide |
| Letting the AI write numbers or final reasons | 11 of 39 reasons in our trial were false |
| Ranking ideas nobody tested, such as "fix the data feed" | There is no measured result. They become proposed tests |
| One total for all savings | It would present freed time and estimates as cash |
| Public support datasets as proof of accuracy | They have no record of the truth. We use them to test reading and wording only |
| Phone notes as replies | A note is not what the customer heard. Such cases are listed, not judged |

## 12. Words we use

| Word | Meaning |
|---|---|
| Enquiry | One customer request, with every message, case and contact that belongs to it |
| Send time | When the reply left. Only records visible then can prove it right or wrong |
| Unknown | The records do not decide it. Never the same as failed or zero |
| Low and high end | Low: only what is proven. High: if every unknown had gone wrong |
| Arm, group | One way of handling enquiries: staff, agent v1, agent v2 |
| Critical failure | One the company cannot accept, such as an answer about the wrong shipment. It stays visible after a person repaired it |
| Repeat contact | The same request again within 7 days |
| Criteria document | A short file with the company's limits, prices and priorities |
| Export | The folder of files that the evaluator reads |
| Open check | A check that the records do not settle. A person can answer it in `open_checks.csv` |
| Run bundle | The saved result of one analysis, with fingerprints of its inputs |
