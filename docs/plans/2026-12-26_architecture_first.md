# Plan: finish the architecture first

Status: **approved 26 Dec 2026. Stage 1 is built** (section 7) and stage 2 is built, waiting for the labels of its last step (`2026-12-26_stage2_intake_and_verification.md`). Stage 3 is built and measured (`2026-12-26_stage3_value_and_recommendation.md`). Stage 4 is done except for the run with hosted models (`2026-12-29_stage4_whole_system.md`, sections 7 to 19). Stage 5 is proposed in section 19 there.

**Order agreed on 26 Dec 2026:** build the architecture in the report from end to end, test it, then improve what the results show is weak. Look for more data only if the tests show that data is the limit.

## 1. Four rules for every stage

1. **AI reads meaning, code checks facts.** The AI says what the customer wants and what the reply claims, with an exact quote. Code compares claims with records and does all calculations.
2. **One common core, one setup per field.** Shipping words, statuses and reference formats live in the setup, not in the core.
3. **Expect little data.** Each result states which data level it needs. Missing data gives "not checkable", never a guess.
4. **No new shipping rules** until the whole system runs, unless a test is wrong without one.

## 2. Where we are

| Component | Works today | Missing from the agreed design |
|---|---|---|
| C1 Intake | Our format and one Salesforce-shaped export | A setup per field and company; stated data level; AI-suggested column mapping that a person approves |
| C2 Verification | Fixed rules, AI reader with checked quotes | Reading the whole conversation; sending rule/AI disagreements to review; results without tracking data |
| C3 Metrics | Rates with bounds and unknown counts | Metrics chosen by the company's criteria; the Fall I7 changes |
| C4 Comparison | Validity checks, replay | The Fall I7 changes |
| C5 Financial | Ledger and approval packages | AI-drafted formulas, approved by Finance |
| C6 Recommender | Safety gates and review store | AI diagnosis and five-run ranking, with the reference check |

**The split is realistic.** Seven of the 34 evaluator files hold most of the shipping logic: `replies`, `tracking`, `claim_reader`, `claim_checks`, `eta_claims`, `verification` and `input_quality`. C3 to C6 are almost free of it.

## 3. Stages

### Stage 1. Core and setup
- Move shipping statuses, words, reference formats, limits and AI prompt examples into `fields/shipping/`.
- Add a **criteria document**: a short file with the company's priorities, limits, rates and period. It replaces the fixed values in `policy.json`.
- **Done when** every shipping result is identical before and after the move, and a small second setup (airline words and statuses) loads without changing core code.

### Stage 2. C1 and C2
- C1 records the data level and what the times mean. For an unknown format, the local AI suggests a column mapping, code checks it and a person approves it.
- C2 reads the **whole conversation**: what the customer wants, whether each reply answers it, what it claims or promises, and who sent it (CRM account first, then the message itself, otherwise unknown).
- When rules and AI disagree, the case goes to review.
- **Messages only** must give useful results: topics, answered or not, response time, repeat contacts, open promises, contradictions.
- **Done when** it is measured on synthetic conversations with known answers and on a sample of **real** UPS and airline messages labelled by a person, against the rules-only result.

### Stage 3. C5 and C6
- C5: the AI drafts a formula from the criteria document. Code checks units and sources, and Finance approves.
- C6: the AI names root causes with evidence IDs and proposes a ranking in five runs. Code applies the limits first and compares with the reference ranking. The company decides.
- **Done when** one command runs C1 to C6 on synthetic data and every number and reason traces to its records.

### Stage 4. Test the whole system
- Run it at each data level and compare with the known truth: wrong verdicts, unknowns, missed failures.
- Compare the local model with a stronger hosted model on the same cases, **synthetic or public data only**, with a spending cap set by the team.
- List the weaknesses by size and fix the largest first. The uncounted repeat contacts belong here (`2026-12-26_container_matching.md`). The container fix was moved to the start of stage 3. The count of repeat contacts in the demo (0 proven of 78) is in `2026-12-26_stage3_value_and_recommendation.md`, section 8.

### Stage 5. Decide about data
For each remaining weakness, ask: is it the design, the model or the data? If it is the data, the first candidate is airline messages checked against official US flight records. The original public set has message times (checked 26 Dec 2026). The flight records hold final times only, not earlier estimates.

## 4. Effect on the Spring plan

- This brings forward the separation of core and setup (part of T6) and the AI work of T5.
- **Mohamad owns** the I7 changes, the C6 AI and the second support field. Agree on the split before stage 1, because both of us would edit the same files.
- M1 (26 Jan) freezes the shipping core. Stage 1 should finish before it.
- T3 stays separate: the hidden test cases are not used while building.

## 5. Risks

| Risk | What we do |
|---|---|
| Moving code changes results | Compare all outputs before and after; existing tests stay |
| The local model misreads messages | Checked quotes, review for disagreements, measured error rate |
| The core becomes too general | Add to the core only what both shipping and the second setup need |
| Too much at once | One pull request per step, each reviewed before the next |

## 6. Decisions needed

1. Approve the order of the stages.
2. Who labels the sample of real messages in stage 2? *We recommend Bahaa and Mohamad label separately, then compare.*
3. Agree with Mohamad on who does which part.

## 7. Stage 1 result (26 Dec 2026)

- `fields/shipping/` holds the shipping knowledge that was inside the seven checking files. `fields/airline/` is a first small second setup.
- **Shipping results did not change.** 119 result files (56 scenario folders and the demo, `tiny` and CRM sets, with and without a stand-in reader) were compared before and after. All values are equal except the recorded fingerprint of the code. The AI prompts and schema have the same fingerprint as before.
- An airline export runs through the same core in tests: a correct status is supported, a status that was not true yet is contradicted, and a reply about another flight fails.
- `evaluator/company_criteria.py` reads the criteria document (`--criteria`). The shipping example gives exactly the current policy.

**Not done in stage 1**
- Table and column names stay as they are (`shipments.csv`, `booking_ref`, `container_refs`). An airline flight uses the same tables. Renaming them would change every evidence reference.
- Advice texts in `recommendation.py` and some intake messages still speak of shipments. They change with stages 2 and 3.
- The app uses the policy file; the criteria document works from the command line only.
- Priorities are read and saved, but no component uses them yet. Prices are used since stage 3, step 3.
- The airline setup does not read departure estimates, the most common airline statement. It has not been tested on real messages.
