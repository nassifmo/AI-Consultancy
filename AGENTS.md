# AGENTS.md — FYP 78: KPI-Based Valuation of AI Deployments

Shared context for every coding agent (Claude Code, Codex, Cursor, Copilot, Gemini, ...) and every person on the team.
Read this file first, then **`docs/HANDOVER.md`**: the whole project in one document, with its state, the next steps in detail, agreed designs, test results, weak points and open questions. Then read the plan of the step you work on. Keep them current: see "Updating this file".

Last updated: 2 Jan 2027 (between Fall 2026 and Spring 2027, which starts 13 Jan).

## 1. The project in one paragraph

EECE 501/502 Final Year Project 78, American University of Beirut. Students: **Bahaa Hamdan** and **Mohamad Nassif**. Advisor: **Dr. Imad Moukadem**.
We build an **independent evaluator** that measures what an AI customer-service agent is worth to the company that deployed it.
It verifies each sent reply against the records available when it was sent. It turns the company's own KPIs into rates with bounds and attributes differences only under a valid comparison. It values them with Finance-approved costs and recommends next options, which a person decides.
The first field is **shipment-status and delay enquiries** (container shipping). The design keeps a common core apart from the per-field setup, so new fields can be added.
All Fall results use **synthetic data**. **CMA CGM** replied and is deciding on a pilot. The MSFEA Career Center helped identify further companies.

## 2. Where everything is

Everything is on one branch, `claude/epic-einstein-wq4205` (the default). Branch `fyp-78-project-documents` is a **frozen snapshot** of 24 Dec 2026, kept only because the final report cites it; do not work on it.

| What | Where |
|---|---|
| **Full handover** (state, next steps, designs, lessons, open questions) | `docs/HANDOVER.md` |
| Code | repository root (`evaluator/` common core, `fields/` one setup per field, `datagen/`, `pilot/`, `replay/`, `app.py`, `tests/`) |
| **Current work plan** (architecture first, five stages) | `docs/plans/2026-12-26_architecture_first.md` |
| **Plan of stage 4**, the whole system on files like a company's (steps 1 to 5 done, with results; section 10: what we leave to a stronger model, and the order from here) | `docs/plans/2026-12-29_stage4_whole_system.md` |
| Plans with results: stage 2 (C1, C2), stage 3 (C5, C6), container rules | `docs/plans/2026-12-26_stage2_intake_and_verification.md`, `..._stage3_value_and_recommendation.md`, `..._container_matching.md` |
| Fall final report (PDF, 108 pp.) — **the authoritative design** | `docs/reports/2026-12-08_FYP78_Final_Report_Fall_2026.pdf` |
| Report LaTeX source, figures, meeting minutes (9 records) | `docs/reports/2026-12_final_report_latex/` |
| Fall defense deck (HTML) | `docs/presentations/2026-12-08_FYP78_Fall_Defense.html` |
| Validation scripts behind report Section 5.4.4 | `validation/` (see its README) |
| Earlier documents archive (zip) | `docs/archive/FYP_78_Project_Documents_2026-12-04.zip` |
| Project history and decisions log | `docs/PROJECT_CONTEXT.md` |
| November architecture plan (superseded in parts by the report) | `docs/ARCHITECTURE_PLAN.md` |
| Run guide, grading rules, tests | `README.md`, `EVALUATOR_GRADING.md`, `RULES_FOR_REVIEW.md`, `TEST_REPORT.md` |
| Data generator and dictionary | `datagen/` (`datagen/README.md`), `docs/DATA_DICTIONARY.md` |
| **What data we may ask companies for** (levels, limits, test results) | `docs/COMPANY_DATA_PROFILE.md` |
| **Hosted models through OpenRouter** (rules, setup, commands, how we decide) | `docs/HOSTED_MODELS.md` |
| **What a CRM holds**, public datasets checked, how we build realistic data | `docs/CRM_DATA_MODEL.md` |
| Pilot preparation | `PILOT_PREPARATION.md`, `pilot/`, `pilot_prospect/`, `acquisition/` |

Report text is easiest to search in the LaTeX (`docs/reports/2026-12_final_report_latex/`): `Chapter_3.tex` (requirements, architecture, component design), `Chapter_5.tex` (prototype, iterations I1–I7, validation), `Appendix_B.tex` (Spring plan, owners, risks), `Appendix_D.tex` (settings).

## 3. Architecture (six components)

**Core and fields.** `evaluator/` is the common core. Everything specific to a field (statuses, words, reference formats, AI prompts) lives in `fields/<name>/`: `shipping` (complete) and `airline` (a first small setup: status and arrival estimates only). An export names its field in `export_metadata.json` (`"field"`; missing means shipping). Do not add field words to the checking core; a test enforces it for the main shipping terms. A company's limits come from its criteria document (`--criteria`, examples in `fields/*/criteria.example.yaml`).

Lane A values the current deployment. Lane B tests alternatives with the **same** checks and scores.

| Component | Job | Status |
|---|---|---|
| **C1 Data Intake** | Map exports with versioned rules, SHA-256 fingerprints, list every issue with its source row, no silent corrections, approval bound to exact files For files in an unknown format, `python -m pilot propose` drafts the mapping (names, then the local AI, checked by code); a person answers its questions before approval (`pilot/first_mapping.py`) | Built (`pilot/`, `intake_ui.py`, `evaluator/input_quality.py`) |
| **C2 Data Verification** | Check each sent reply against records visible **at send time**. Two passes: fixed rules first, then a **local** AI reader whose claims count only with a verified **verbatim quote**; otherwise "needs review" / "unknown" | Partly built: rule checks and the quote-checked reader work. A second reader covers whole conversations and sends rule/AI disagreement to review (`conversation_reader.py`); `--conversations` turns its readings into messages-only results (`conversation_results.py`). The local AI answers short questions about each sentence (`sentence_reader.py`), two answers must agree, and code reads the digits of a time (`stated_times.py`). A stated fact that no check settled keeps the enquiry unknown. If the rules and the AI read a different arrival time or status, that check becomes unknown and a person decides (`reading_disagreements.csv`). `enquiry_type` and reply `purpose` are derived only for Salesforce-shaped files (`pilot/salesforce.py`), otherwise supplied as labels (`evaluator/verification.py`, `claim_reader.py`, `claim_checks.py`, `eta_claims.py`) |
| **C3 Metrics Evaluation** | Company KPIs as rates with numerator, denominator, window, unknown count, **bounds** and enquiry IDs | Built (`evaluator/metrics.py`) |
| **C4 Comparison** | Validity gate (concurrent randomization, SRM test), one evidence grade per comparison, safety bounds; replay or live split for alternatives. **Coverage warnings:** the share of each group that could be checked, the difference among known results and its tipping point | Built (`evaluator/comparisons.py`, `attribution.py`, `coverage.py`, `replay/`) |
| **C5 Financial** | One ledger for passes A and B; cash, released capacity and estimates kept separate; every line traced to an invoice, approved rate or **AI-drafted, Finance-approved formula** | Built. Counts of what can be priced (`evaluator/quantities.py`: low and high ends, one consequence on one line). Price sentences of the criteria document become prices that Finance approves (`evaluator/prices.py`: the AI links, rules read the numbers, a person answers doubts). `evaluator/value.py` puts both together: cost per workflow, saving per alternative from worst to best case, half-estimate test, break-even. Records limit a missing amount (a staff record by its times, AI use by the whole bill); it is never guessed. The difference of two proven costs is **not** a proven saving; use the range |
| **C6 Recommender** | Guardrails first; **the AI diagnoses root causes and proposes the ranking**; a reference weighted ranking is only a check, and the AI must explain each difference; five runs; evidence IDs for every reason; **the company decides** | Deterministic gates and review store built. Causes built (`evaluator/causes.py`: rules over the run log, records and reply; `cause_reader.py`: the local AI reads only what the rules leave open; a repeated cause counts after a person confirms it). Ranking built (`evaluator/ranking.py`, `ranking_reader.py`): limits, facts that the company cares about, reference ranking from its `weights`, five runs. For each pair the AI picks the fact that matters most, and code derives the order. **All six components in one command:** `--recommend` (`evaluator/recommend.py`) writes one page whose numbers open their records. Files without groups (level 1) need no `--today`: the page then describes today's handling as a whole and credits nobody (`evaluator/one_group.py`). People's answers to open checks (`findings.py`), confirmed causes and approved prices go back in with `--reviewed`. `evaluator.decisions choose` stores the company's decision |

**Fall changes from the ground-truth check (iteration I7).** Built on 28 Dec 2026 (`evaluator/coverage.py`): the coverage gap beside every estimate with a flag above 5 points, the known-outcome estimate with its tipping point, and a flag for arms with more than 10% unknown outcomes. **Not yet in code (Spring T1, owner Mohamad):**
- Add cross-file content-defect checks.
- Stream results to disk, so writing the output stays under 1 GiB.

**Stage 3 is complete (29 Dec 2026).** C1 to C6 run end to end and were measured on 140 invented datasets with a known answer (`validation/whole_system.py`): no wrong conclusion from the records alone. These trials used our own column with the content of each reply, so they test the calculation, not the reading. Differences of $14 to $16 per enquiry were found in 57 of 60 trials; differences near $6 mostly need people's answers to the open checks first.

**Stage 4, step 1 is done (30 Dec 2026):** the same system on files like a company's, read by the local AI (`validation/company_files.py`). Only 212 of 1,461 enquiries got a right verdict and 83% stayed unknown, mostly because our own checks knew few wordings of a status or a time. In 120 of 216 "solved" enquiries a stated fact was never checked.

**Stage 4, step 2 is done (1 Jan 2027):** any wording in English, French or Arabic can now be checked, and a stated fact that no check settled keeps the enquiry unknown. On the same files 769 verdicts are right, 43% stay unknown, and no "solved" enquiry holds an unchecked fact. **Fair test on two new companies:** 708 of 1,530 right (46%), 49% unknown. Only 12 of 210 true failures were found at that point (60 after step 3c). In 146 of the 210 the customer asked again, which we cannot prove yet (step 5), so never quote a solved rate alone.

**Stage 4, step 3 is done (1 Jan 2027):** a date without an hour counts as the whole day (`WholeDay` in `evaluator/stated_times.py`), so its error has a low and a high end. The company says whether its dates are local or UTC (`dates_in`). On the same saved readings 977 of 1,461 and 940 of 1,530 verdicts are right, 28% and 33% stay unknown, and there is no new false alarm. **Step 3c is done as well:** the company states from how many hours on a wrong arrival time counts as failed (`eta_failed_after_hours`; empty: the result stays unknown). With 6 hours, 60 of 210 failures are found instead of 12. 70 still count as solved and 80 are unknown, mostly because the customer asked again (step 5).

**Stage 4, step 4 is done (1 Jan 2027):** the company explains the words of its case records (`cases` in the criteria document, `evaluator/case_words.py`), and an unexplained word never proves anything. An enquiry that was answered rightly does not wait for a delay recorded later. Contacts without a group widen the result instead of blocking the comparison (`possible_follow_ups` in `evaluator/cohorts.py`). A reply that only asks for a number has no possible price. 1,087 of 1,461 and 1,073 of 1,530 verdicts are right, 18% and 21% stay unknown. All 8 options have a value with the true saving inside its range, but the ranges are still too wide to decide. 90 of 210 failures count as solved, 71 of them because the customer asked again.

**Stage 4, step 5 is done (1 Jan 2027):** an enquiry is solved only if the customer did not ask for the same thing again inside seven days (`evaluator/asked_again.py`). The word rules and two agreeing answers of the local AI compare both messages. If the records held nothing new since the answer, asking again counts; after news the company decides (`repeat_counts_after_news`). A later contact that nobody can judge makes the enquiry unknown, not solved. On new files with realistic later messages, 195 of 326 failures are found instead of 104, 44 count as solved instead of 138, and no false alarm is added. 132 of 188 true repeats are found (70%, aim 80%); 45 of the other 56 need step 6.

**Stage 4, step 6 is done (2 Jan 2027):** three more questions for the company: may we read a number with one typing mistake (`mistyped_numbers`), which container gives the status of a booking (`status_if_units_differ`), and does a question about the whole booking after one about its container count as asking again (`unit_then_whole_is_repeat`). Empty answers change nothing. On the same four companies 2,341 of 2,927 verdicts are right (80%, 76% before), 16% stay unknown, 221 of 326 failures and 163 of 188 repeats are found, with 5 more false alarms. There is no default for the containers: the wrong answer turned 83 right replies into failures.

**Stage 4, step 6b is done (2 Jan 2027):** the report's rule for several measures (`confidence_for` in `evaluator/comparisons.py`). The company's `outcome` is the main measure and keeps the 95% interval; the four others need 98.75%. In 100 trials with two identical agents the page names a false difference in 3 instead of 13.

**Stage 4, step 3b is built but not run (2 Jan 2027):** the connection to hosted models (`evaluator/openrouter.py`) and the comparison (`validation/compare_models.py`). It waits for the key and the amount that may be spent. Never ask for the key, write it down, or run with `--spend-up-to` unless the person gave that amount.

**Do not work on what a stronger model is expected to do** (question wording, missed statuses, causes left open, speed). Of the 626 enquiries still open, a better model can settle 130; our own rule for dates without an hour settles 265, and 231 need more data or a company's answer. The new companies show the same shares. Step 3 has since settled most of the 265. Order from here: `docs/plans/2026-12-29_stage4_whole_system.md`, section 10.

**Realistic data work (added 24 Dec, owner Bahaa, before the C2 work):** a first version is built (`datagen/crm_export.py`, `pilot/salesforce.py`; status in `docs/CRM_DATA_MODEL.md`, section 5). The full scope is to derive `enquiry_type` and reply `purpose` from the messages, make the synthetic messages realistic, add a test set per data level, and make intake ask what tracking times mean. See `docs/COMPANY_DATA_PROFILE.md`, section 5, and `docs/CRM_DATA_MODEL.md`, section 5. Never commit rows from public support datasets.

## 4. Non-negotiable rules

1. **Company data is processed only on the team's machines, by a local LLM** (Ollama, Qwen2.5-7B-Instruct). It never goes to a hosted model or external service. Hosted models (bought at OpenRouter, with spending caps) may be used **only on synthetic or public data**.
2. Never commit company data, credentials, API keys or personal data. `finance_packages/`, `decisions/` and generated datasets are git-ignored on purpose.
3. Missing evidence is **unknown**, never assumed. Logs show participation, not causation. Released time is capacity, not cash, unless spending changes.
4. Never claim the local model makes no mistakes. Reliability comes from the checks: verbatim quotes, rules, bounds and human review.
5. Suggested actions never change a deployment. A person reviews and decides.
6. Base claims on checked sources. Never invent facts, numbers or references.
7. Build for the minimum company data: CRM records plus tracking history with recorded times. Everything else is optional, and a missing file makes a result unavailable, never guessed. Never request individual salaries.
8. Keep reviewed fixtures byte-exact. They are matched by SHA-256 (see `.gitattributes`).

## 5. Run and test

Use Python 3.11 with `requirements-lock.txt` (Windows-tested); see `README.md` for setup and the Streamlit app.

```
python -m datagen.scenario_library --write   # test data, git-ignored: run once before the tests
python -m pytest -q                      # full suite; at least `python -m pytest -q datagen` before committing datagen changes
python -m datagen.build_datasets --out-root datagen/datasets/release_1 demo   # also needed by the tests
python -m evaluator --exports <dataset>/exports --analyze
python -m evaluator --exports <dataset>/exports --criteria fields/shipping/criteria.example.yaml --recommend --today human_baseline --output-dir runs
python -m streamlit run app.py --server.address 127.0.0.1
```

`docs/DATA_DICTIONARY.md` is generated: edit `datagen/dictionary/dictionary.yaml`, then run `python -m datagen.dictionary_tools render`.

## 6. Key Fall results (synthetic data, report Section 5.4.4)

- **Ground truth:** the verified gain was +8.9 points against a true +0.7, because evidence coverage differed (72.7% vs 82.2%). This is the reason for the I7 changes above. *After Fall:* with the container fix of 26 Dec 2026, the same data gives +3.4 points (95% interval −1.3 to 8.0) with 9.6% and 5.2% unknown; since stage 4, step 5 it is +3.3 points with 13.2% and 8.9% unknown, because a later contact without a text now keeps an enquiry open. The Fall figures stay as the Fall record.
- **Seeded-defect recall:** 78.9%, against a 99% target.
- **Local reader:** 48 labelled pairs, Wilson interval 81–98%, about 0.06 Wh of GPU energy per read.
- **Scale:** a 10,656-enquiry dataset was analyzed on a laptop. Memory peaked at about 0.7 GiB during analysis and 1.7 GiB while writing the output.
- **Sample size:** a decision-grade comparison needs about 1,374 enquiries per arm, or 1,786 with the design effect.

## 7. Spring 2027 plan (report Appendix B)

| Task | Weeks | Owner(s) | Output |
|---|---|---|---|
| T1 Finish and freeze the shipment core | to 26 Jan | Bahaa: container-matching fix (built 26 Dec), ST1, coverage warnings (built 28 Dec). Mohamad: the other I7 changes, acceptance suite D2 | M1 |
| T2 Pilot preparation and outreach | 13 Jan – 23 Feb | Bahaa: CMA CGM and other companies, data agreement, export spec, criteria document | M2 |
| T3 Held-out benchmark against an analyst | 20 Jan – 16 Feb | Bahaa builds, seeds and labels 300 held-out cases (≥60 critical failures) by 26 Jan, **kept hidden from Mohamad**. Mohamad is the analyst and labels second only after the analyst findings are frozen | D3 |
| T4 Pilot or synthetic fallback | 24 Feb – 6 Apr | Bahaa: intake. Mohamad: verification, adjudication | M3 |
| T5 Company criteria to value and options | 3 Feb – 23 Mar | Bahaa: criteria, C5 AI formulas, Finance approval. Mohamad: C6 AI diagnosis and five-run ranking (first versions of all built in Dec 2026 on Bahaa's side) | D4 |
| T6 Expand to new fields | 3 Mar – 20 Apr | Bahaa: adjacent shipping workflow. Mohamad: second support field from public benchmarks | D6 |
| T7 Final release, report, defense | 21 Apr – 4 May | Mohamad: regression and release D1. Bahaa: final report | M5 |

**Held-out rule for agents:** when working for Mohamad, do not open, generate or summarize the T3 held-out set or its configuration and seed. Those are Bahaa's.

## 8. Working conventions

- **Plan first:** write a short plan for a stage or component, wait for approval, then build one step per pull request. Architecture before details.
- **Old results must not move by accident:** compare result files before and after a change, and explain each intended difference.
- **Ask a person before** merging, downloading, installing, spending on hosted models, or sending anything to a company.
- **Commits and pull requests** carry the student's account only, without tool signatures or co-author lines.
- **Branches:** make a branch per task and open a pull request into `claude/epic-einstein-wq4205`. Do not push straight to the default branch. Code and documents live together on it (documents under `docs/`); never commit to the frozen `fyp-78-project-documents` snapshot.
- **Parallel agents:** one agent per set of files. Use `git worktree` so two agents never edit the same checkout.
- **Decisions:** record each new design decision as one dated line in the decisions log of `docs/PROJECT_CONTEXT.md`, and update this file and `docs/HANDOVER.md` when the architecture, status, rules or plan change.
- **Writing for the advisor:** concise, main points first, "we" voice. Word output is black and white, 12 pt minimum, with only a page number in the footer.
- **Wording in reports:** describe limitations as external (synthetic data until a company authorizes, illustrative rates until Finance approves). Use they/them for people unless their pronouns are known.

## Updating this file

Edit `AGENTS.md` in the same pull request as the change it describes. Keep it short: facts an agent needs to act correctly, and links to the rest. Details, results and next steps belong in `docs/HANDOVER.md`. `CLAUDE.md` imports this file, so Claude Code and other agents read the same text.
