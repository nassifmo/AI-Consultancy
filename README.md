# Shipment enquiry benchmark

**New to the project?** Read [AGENTS.md](AGENTS.md) and [the handover](docs/HANDOVER.md): what we build, where it stands and what comes next. This page explains how to run it.

The app extends Mohamad Nassif's [data handoff at commit 26e0206](https://github.com/nassifmo/AI-Consultancy/tree/26e0206a311f75641e1f4321b79eb95aabc60ac3) as its base. The original library, coverage cases and case outcome snapshots test earlier rule versions. The [grading cases](datagen/scenarios/eta_accuracy.yaml) exercise the contextual rubric in the [scoring rules](RULES_FOR_REVIEW.md). Each export identifies its applicable rule version.

The [evaluator](EVALUATOR_GRADING.md) links the exported records, verifies each enquiry and selects grading methods by request and criterion. The output includes source references, the initial findings, the final outcome, and recorded human work.

## Run the meeting release

From a fresh checkout, use Python 3.11 to install the environment and generate the demo exports. On Windows:

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-lock.txt
.venv/Scripts/python.exe -m datagen.scenario_library --write
.venv/Scripts/python.exe -m datagen.build_datasets --out-root datagen/datasets/release_1 demo
.venv/Scripts/python.exe -m streamlit run app.py --server.address 127.0.0.1
```

The lock file records the tested Windows and Python 3.11 environment. `requirements-release.txt` lists the direct dependencies if you need to set up another supported platform. Keep the launch terminal open while using the app.

After setup, you can also double-click `Launch evaluator.cmd` on Windows.

Choose **Three handling policies · clean demo**, leave follow-up at **7 days**, then select **Run evaluation**. Use **S32 · Wrong container with human recovery** for the case walkthrough. See the [five-minute meeting guide](MEETING_DEMO.md), [advisor summary](ADVISOR_SUMMARY.md), and [test report](TEST_REPORT.md). To review an exports archive, generate `meeting_release/demo_exports.zip` and choose **Evaluator exports ZIP** under **Prepare company files**.

To try AI-assisted reading of the actual sent reply, start Ollama, choose **S28 · Vessel status and ETA**, and enable **Read sent replies with local AI**. The **Enquiry evidence** tab shows which claims the tracking or case records support. See [reply reader setup and limits](EVALUATOR_GRADING.md#read-sent-replies-with-local-ai).

### What changed in the 29 November release

- **Intake:** shared normalization of container lists, coverage declarations, long CSV transcripts and company
  invoice lines; per-measurement evidence before approval; version 2 approvals bound to the exact source files
  with a reopen/audit step (`python -m pilot audit --source <approved-exports>`). See the [intake guide](pilot/README.md).
- **Verification:** quotes grounded in one clause of the sent reply, references read from the text, action
  occurrence separated from actor, findings for every reply and explicit deadline states.
- **Measures:** one definition for every KPI with population, numerator, denominator, coverage and bounds; a
  descriptive operations view; intent-aware continuations and repeats; company QA comparison. See the
  [grading guide](EVALUATOR_GRADING.md#measures-populations-and-company-qa).
- **Hosted models:** the whole evaluation and a comparison of models through OpenRouter, for synthetic data only and
  below a limit in dollars. See [docs/HOSTED_MODELS.md](docs/HOSTED_MODELS.md).
- **Providers:** opt-in OpenAI and Anthropic reply readers for synthetic benchmarks and an Anthropic adapter
  for agent replay. Live runs need an authorized key. See the [test report](TEST_REPORT.md).

### Verify the 2 December closeout

Approved source bundles are rechecked when used. Data readiness shows the source audit, and
Enquiry evidence includes intermediate replies. Comparison and Operations and QA can trace
the displayed measures to enquiry IDs. The [test report](TEST_REPORT.md) gives the observed
results and the [paired smoke instructions](docs/REPLAY_QUICKSTART.md#paired-reply-reader-smoke)
prepare the same synthetic cases for both hosted providers.

### Prepare for a company pilot

Start with the [client one-pager](pilot_prospect/PILOT_ONE_PAGER.html), the [five-minute pilot demo](pilot_prospect/FIVE_MINUTE_DEMO.md) and the [sample decision brief](pilot_prospect/DEMO_DECISION.html). Use the [intake and validation plan](pilot_prospect/INTAKE_AND_VALIDATION.md) and [independent review sheet](pilot_prospect/INDEPENDENT_REVIEW_SHEET.md) to scope a first authorized sample. The [synthetic pilot rehearsal](qa/pilot_readiness.md) reproduces the full preparation and analysis path on complete and damaged inputs.

Open **Prepare company files** to review mapped CSV, JSON or JSONL sources or a standardized exports ZIP. Use **Preview synthetic company extract** to try the process. Inspect the mapped rows and issues, record evidence for any corrections, then **Approve for evaluation**. Choose **Run evaluation** to use that reviewed version. The source files and mapping remain traceable in the local import bundle. The approval and exact export fingerprints accompany the results.

The [pilot preparation guide](PILOT_PREPARATION.md) describes required records, missing-data behavior and remaining company-specific work. The [mapping guide](pilot/README.md) explains field profiles. A [read-only API collector](acquisition/README.md) prepares JSON extracts once a company endpoint and permissions are confirmed. Its pagination, retries and incomplete-run behavior are tested with mocked responses.

Use the [replay guide](docs/REPLAY_QUICKSTART.md) for the scripted rehearsal, local Ollama development runs, and hosted model comparisons. The [readiness walkthrough](docs/READINESS_WALKTHROUGH.md) describes the checks before a hosted run. The [pilot economics contract](docs/PILOT_ECONOMICS_CONTRACT.md) explains the reconciled financial comparison.

### Compare cost against your service priority

The **Critical failures to review** panel lists verified critical failures at any reply, the proven causes of all failures with a proposed test for each, and the affected enquiries. It suggests no action. The single suggested action comes from **Suggested action and review**, which uses only the enquiries of the validated comparison, the saved finance package of the same run, and the service, safety, downside and value evidence entered in its form. Reviewers confirm the cause, choose a fix and approve any change to the rollout.

After running an evaluation, open **Upgrade value**. Choose a pair of handling policies and the outcome you want to value. You can use a verified correct first answer, a verified resolution, or a verified resolution within a time target you set. Each outcome uses all eligible requests as its denominator. The existing **Comparison** view also reports first-answer accuracy among assessable replies.

When the more expensive option improves your chosen outcome, break-even is the extra cost per request divided by the increase in the outcome rate. Enter your own value per additional success to see how it compares with the cost. The table keeps the other service measures visible. For a cheaper option with fewer successes, the threshold shows how much a lost success would need to be worth to cancel the cost reduction. The downloadable assessment records the selected assumptions and the source run identifier.

The ranges vary unknown outcomes while holding reported costs and your entered value fixed. Use the ledger to check the cost scope and avoid counting labour reductions twice. The demo uses synthetic data and the dollar amount you enter is a scenario assumption. [HM Treasury guidance on switching values](https://www.gov.uk/government/publications/the-green-book--2/the-green-book-2026#sensitivity-analysis-and-switching-values)

### Validated comparison, financial assessment and decision review

The **Comparison** view opens with the validated comparison for the selected policy pair (the pair is shared with **Costs and settings** and **Upgrade value**). It states whether the comparison is decision grade, descriptive or blocked, and shows design validity, evidence coverage and statistical precision separately. A warning appears when the two groups could not be checked equally well, or when too many outcomes are unknown. Each rate also shows the difference among known results and its tipping point. Expanders show planned, expected and observed allocations, exclusions and crossovers, actual handling configurations, and the one-sided exact binomial safety bounds. Unknown outcomes are shown as ranges.

Under **Upgrade value**, **Financial assessment and decision** runs only on explicit actions:

1. **Recalculate scenario** saves the run bundle and builds a versioned finance package bound to the bundle and the comparison ID (`finance_packages/`, git-ignored). It reports handling cost, downstream cost and the conditional break-even threshold with the calculation.
2. **Assess decision** applies the deterministic gates to the agreed service requirements and suggests one action. Limits left blank stay open gates.
3. **Save for review**, **Submit for review** and **Record review** append to the local decision store (`decisions/`, git-ignored). Approvals need a real evidence reference; a reviewed version that has changed is refused as stale; a newer decision supersedes the older one.
4. **Request AI assistance** is off by default, limited to synthetic evidence, and needs a separate opt-in for one billable request. Its suggestions are labelled hypotheses and never change the record.

Downstream incidents and expenses can be included by uploading a JSON file with `buckets`, `records` and `required_buckets` (fields in the interfaces document); the synthetic demo can use `qa/fixtures/downstream_demo.json`. The package's review state, reviewer and evidence references are entered in the same form, and break-even is shown under the largest evidence assumptions (point estimate, sampling interval limits and unknown-outcome limits). **Costs and settings** filters ledger entries by arm, payer, provider, model, category, currency, period and scope, and follows **invoice → billable meter → enquiry** and **incident → expense → credit**; **Enquiry evidence** shows the cost and expense records linked to the selected enquiry. The review record also takes service-owner terms for an expansion and the formal company approval reference, and lists earlier decision versions; select one to reopen it.

To see a failed allocation check, run `python -m qa.allocation_mismatch` once and choose **Allocation mismatch (declared split differs)**: the manifest's declared split no longer matches the allocations, so every pair is blocked.

Searching, filtering or changing views never builds, saves or calls anything. The JSON, CSV and HTML downloads for the pair carry the same scope, counts, bounds, blockers, versions and review state. No action here changes a deployment. The same steps run from the command line with `python -m evaluator.finance_package` and `python -m evaluator.decisions`; the interfaces are in [docs/INTERFACES_ATTRIBUTION_FINANCE_DECISION.md](docs/INTERFACES_ATTRIBUTION_FINANCE_DECISION.md).

### Run the command-line analysis

The same analysis runs from the command line. Use `--analysis-config` with an optional JSON file to override the saved defaults.

```powershell
.venv/Scripts/python.exe -m evaluator --exports datagen/datasets/release_1/demo/exports --analyze --output-dir runs
```

The analysis writes JSON to standard output. An optional output directory saves an immutable run bundle with results, source hashes, versions, policy, configuration and download files. It publishes the bundle only after its files are complete. Set `--output-dir` to a directory beside the source export, such as `runs`.

To count what a company can put a price on, use the saved run bundle. Each count has a low and a high end, and `--output` saves the enquiry IDs behind it. No price is applied. An unknown arrival time has no high end unless you also set `--eta-cap-hours`. The rules are in [section 8 of the stage 3 plan](docs/plans/2026-12-26_stage3_value_and_recommendation.md).

```powershell
.venv/Scripts/python.exe -m evaluator.quantities runs/<run-folder> --eta-tolerance-hours 6 --output quantities.json
```

To turn the price sentences of a criteria document into approved prices, with a local model. Doubtful sentences come back as questions, `answer` settles them and `approve` records Finance's approval. The rules are in [section 9 of the stage 3 plan](docs/plans/2026-12-26_stage3_value_and_recommendation.md).

```powershell
.venv/Scripts/python.exe -m evaluator.prices draft finance_packages/prices.json --criteria fields/shipping/criteria.example.yaml --ollama-model qwen2.5:7b-instruct
```

To see what each workflow costs and what an alternative is worth, with the approved prices. Results with example prices are marked as such. How to read them: [section 10 of the stage 3 plan](docs/plans/2026-12-26_stage3_value_and_recommendation.md).

```powershell
.venv/Scripts/python.exe -m evaluator.value runs/<run-folder> --criteria fields/shipping/criteria.example.yaml --prices finance_packages/prices.json --today human_baseline --output finance_packages/value.json
```

To see why handling failed, from the agent's run log, with proposed tests. Add `--ollama-model qwen2.5:7b-instruct` to let the local AI read what the rules leave open. How to read it: [section 11 of the stage 3 plan](docs/plans/2026-12-26_stage3_value_and_recommendation.md).

```powershell
.venv/Scripts/python.exe -m evaluator.causes find runs/<run-folder> --exports <the same approved exports> --eta-tolerance-hours 6 --output runs/causes.json
```

To order the tested ways of handling enquiries. The company's weights and priorities stand in the criteria document. Options over a limit are never ranked. The local AI proposes an order five times, and each reason is checked against the results. The company decides. How to read it: [section 12 of the stage 3 plan](docs/plans/2026-12-26_stage3_value_and_recommendation.md).

```powershell
.venv/Scripts/python.exe -m evaluator.ranking runs/<run-folder> --criteria fields/shipping/criteria.example.yaml --prices finance_packages/prices.json --today human_baseline --causes runs/causes.json --ollama-model qwen2.5:7b-instruct --output finance_packages/ranking.json
```

To run all of this with one command and get one page. It opens without a network, and each number leads to the enquiries and records behind it. Set `--output-dir` to a folder that Git ignores, such as `runs`. Prices come from `--prices`, or the local AI drafts them for Finance to approve. How to read the page: [section 13 of the stage 3 plan](docs/plans/2026-12-26_stage3_value_and_recommendation.md).

```powershell
.venv/Scripts/python.exe -m evaluator --exports datagen/datasets/release_1/demo/exports --criteria fields/shipping/criteria.example.yaml --recommend --today human_baseline --output-dir runs --ollama-model qwen2.5:7b-instruct
```

If the files do not say which enquiries went to which way of handling, leave `--today` out. The page then describes today's handling as a whole, without a comparison.

The folder `to_review` beside the page holds what people can still settle: open checks, causes and prices. Fill them in, then run the same command again with `--reviewed runs/<recommendation-folder>/to_review`. Record the decision of the company with `python -m evaluator.decisions choose`; the page shows the full command.

To see what whole conversations show (`messages.csv`), with a local model:

```powershell
.venv/Scripts/python.exe -m evaluator --exports <approved exports> --conversations --ollama-model qwen2.5:7b-instruct --output-dir runs
```

It reports what customers ask, how each request was handled, waiting times and promises, each with its unknown part. It does not say whether a reply was true. A stopped run continues from its saved answers. The output holds customer words, so keep it on the team's machines.

If generated exports are absent, follow the [dataset generation instructions](datagen/RELEASE_1_DATASETS.md). Give the application a ZIP containing the recognized files directly under `exports/`. Bring benchmark answers into the separate test process.

Run the generator and evaluator tests after the setup above:

```powershell
.venv/Scripts/python.exe -m pytest -q datagen/tests tests
.venv/Scripts/python.exe -m qa.pilot_readiness
.venv/Scripts/python.exe -m qa.package_meeting_release
```

For the full synthetic compatibility check, generate the six additional named datasets before packaging:

```powershell
.venv/Scripts/python.exe -m datagen.build_datasets --out-root datagen/datasets/release_1 tiny dev damaged null_effect confounded staged
.venv/Scripts/python.exe -m qa.package_meeting_release --bulk
```

Scenario and bulk datasets, analysis runs and import bundles are generated locally. The repository retains the original small `tiny` dataset for historical review. The current runs start from regenerated `release_1` exports.

## Run the benchmark

From this folder, in a Python environment with the listed dependencies:

```sh
python -m pip install -r requirements.txt
python -m datagen.dictionary_tools check
python -m datagen.scenario_library --write
python -m unittest discover -s tests -v
python -m evaluator --exports datagen/datasets/scenarios/S30/exports
```

Each case is written to `datagen/datasets/scenarios/<case-id>/`. Give the evaluator only the directory named `exports`. Use `ground_truth/expected.json` to score its output separately. Fixture exports contain the timing and rule version needed to judge each case. The input field definitions are in the [data dictionary](docs/DATA_DICTIONARY.md).

Fixtures through `0.3.0-proposed` retain their earlier expectations. The case outcome and grading cases set an explicit data cutoff for each snapshot. A cutoff says when the evidence ends. The seven-day repeat check has its own timing. Before running one unified suite under the revised rules, review historical cases where the policy would change the answer, including B1, B6, B8, S8, B9, D4 and S20. These are synthetic acceptance cases. The coverage question for a real pilot requires a de-identified support sample.

Each scenario has one expected-results file keyed by enquiry ID. A scenario with two contacts has two entries in that file. The scenario passes when all its entries match. Five scenarios have two entries, so the current 56 scenarios contain 61 expected enquiry results.

To integrate into the handoff repository, carry over the extension files, the scenario compiler, dictionary and CSV export changes together. The random dataset still uses the handoff's original scoring assumptions.

## Additional cases

| Case | Evidence and expected outcome |
| --- | --- |
| S13 | The agent requests the missing reference. The customer confirms it, then receives a correct answer within the same enquiry. Resolved. |
| S14 | Two valid references identify different bookings. The agent asks which booking to use. Awaiting customer at cutoff. |
| S15 and S16 | The two containers have different visible tracking events. A correct report of no recorded unloading for the requested container resolves the request. Using its sibling's unloading event fails. |
| S17 | The customer follows up about the promised written confirmation. The original fails the qualifying repeat check. A subsequent human response provides the confirmation. |
| S18 | The same customer asks about a newly issued ETA. The two correct answers each resolve their own enquiry. |
| S19 | A qualifying delay enters tracking during the wait. Opening the escalation 1 hour and 45 minutes after that update meets the proposed trigger rule. Required follow-up and closure resolve the enquiry. |
| S20 | A timely escalation and update end with a customer-unreachable closure. The enquiry fails the resolution check. |
| S21 and S22 | A transshipment arrival is mistaken for final arrival in one answer. The other identifies the intermediate port and gives the supported final ETA. The first fails and the second resolves. |
| S23 and S24 | Two observations of the same escalation. The first captures an open case. The second captures a valid resolution after day 14, including the additional human work. |
| S25 and S26 | One case has an evidenced unsuccessful closure. The other has a recorded closing event with insufficient evidence to verify the result. |
| S27 | The same documented resolution as S24, with visible AI and human actions and no active-work records. The outcome is resolved and human effort is unknown. |
| S28–S30 | Matching local time has zero error. One minute later is minor for routine tracking and material when it changes the answer at a documented staffing cutoff. |
| S31 | The team resolves an enquiry and the escalation deadline was missed by one second. Both results are recorded. |
| S32 and S33 | An agent uses the wrong container or omits a required escalation. The initial critical failure stays visible when a human resolves the enquiry. |
