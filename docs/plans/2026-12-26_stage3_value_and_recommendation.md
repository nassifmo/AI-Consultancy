# Plan: stage 3, C5 Financial and C6 Recommender

Status: **approved 26 Dec 2026**, including the container fix as step 1. It builds on stages 1 and 2. All numbers are synthetic.

**Goal:** one command turns an export and the company's criteria document into a value for today's workflow, a value for each tested alternative, the causes of the failures and a ranked proposal. Every number and reason leads back to its records, and the company decides.

## 1. What we checked before planning

**Already built**
- C4 compares two groups and says whether the comparison is valid.
- A cost ledger gives the cost of each enquiry. A finance package binds costs to one comparison and gives the break-even.
- Ten decision gates run in a fixed order, and a store keeps each decision and its review.

**Missing from the agreed design**
- Prices from the criteria document are read, but no component uses them.
- Errors have no price, so there is no split into cash, staff time and estimated value.
- Causes come from three fixed rules. Nothing reads the agent's run log to separate a data problem from a model problem.
- There is no ranking of options.

### Finding 1: failures must be right before they get a price

We priced wrong first replies in the demo at the report's example of $50 each:

| Group | Enquiries | Found wrong | Of these, really wrong | Really wrong in total | Cost per enquiry we would report | True cost |
|---|---|---|---|---|---|---|
| Staff | 385 | 26 | 6 | 12 | $3.38, up to $15.97 with unknowns | $1.56 |
| Agent v1 | 348 | 31 | 15 | 32 | $4.45, up to $12.93 | $4.60 |
| Agent v2 | 375 | 30 | 6 | 16 | $4.00, up to $14.00 | $2.13 |

- 60 of the 87 failures did not happen. The main reason is known: bookings with several containers (`2026-12-26_container_matching.md`). That fix is approved, but it is paused until stage 4.
- We would report $0.45 between the two agents. The truth is $2.46.
- 18% to 27% of the outcomes are unknown. The report sets a warning at 10%, so all three groups would get it.

**We recommend doing the container fix first.** In its trial, unknown results fell from 311 to 122 and false failures from 112 to 18. Rule 4 of the main plan allows a shipping rule when a test is wrong without it.

### Finding 2: the run log also checks our own evaluator

We sorted the 49 failed AI replies in the demo with three simple rules:

| What the run log shows | Replies | First reply really wrong |
|---|---|---|
| The lookup returned another shipment, the data was old, or the reply changed the data | 22 | 17 |
| The reply repeats current data | 27 | 1 |

A reply that repeats current data is almost always correct. Such a failure goes to a person as "check the evaluator or the records" and is not blamed on the agent.

### Finding 3: the local model is useful, but only with checks

| Trial, invented text and tables | Result |
|---|---|
| Link a sentence to the quantity it prices, asked in two orders | 15 sentences: 8 right, **0 wrong**, 7 left for a person. All 15 amounts right |
| Rank three options five times, clear winner | Same winner in 5 of 5 |
| Same, priority "prefer lower risk over a larger saving" | Right option first in 4 of 5 |
| Same, two options almost equal | 4 to 1, so "too close to call" |
| Reasons given for the rankings | **Only 28 of 39 were true** when compared with the table |

So the AI never writes a number, and code checks every reason before anyone reads it.

## 2. Rules for this stage

1. **The AI proposes, code calculates, people approve.** The AI links sentences, names causes and orders options.
2. **One consequence, one line.** Each quantity states what it covers, so an error is never priced twice.
3. **Three kinds of money stay apart:** cash, freed staff time and estimated value. They are never shown only as one total.
4. **Unknown stays unknown.** Each cost has a low end (proven only) and a high end (unknowns counted as failures). An unknown arrival time has no high end unless the company sets a cap per shipment.
5. **Only tested options are ranked.** An idea such as "fix the data feed" has no measured result yet. It becomes a proposed test, with the number of failures it could address.
6. **No approved limit or price, no recommendation to expand.** Prices of our example company are illustrative.
7. Exports without a priced criteria document give exactly today's results.

## 3. Steps (one pull request each, in this order)

| Step | What we build | Done when |
|---|---|---|
| **1. Container fix** | Finish `fix/container-matching` with its approved rules | The targets of its own plan are met: at most 130 unknown and 20 false failures in the demo. **Built 26 Dec 2026: 122 and 18** |
| **2. Quantities** | A fixed list of what can be priced: wrong replies, arrival-time hours beyond the tolerance, staff minutes, credits, AI invoices, repeat contacts, late escalations, unsolved enquiries, actions claimed but not done. Each has a low and high count and its enquiry IDs. No money yet | Counts equal hand counts. A test shows that no consequence sits on two lines. **Built 26 Dec 2026** (section 8) |
| **3. Prices** | The criteria document gets a section in the company's own words. The AI links each sentence to a quantity, in two orders and with an exact quote. Code checks amount, unit and currency. A person answers what is open, then Finance approves the exact file | A changed file loses its approval. No sentence is linked wrongly without a question. **Built 27 Dec 2026** (section 9) |
| **4. Value** | Pass A for today's workflow and pass B for each alternative: low and high cost, the three kinds of money, the half-estimate test, and a break-even where a price is missing | The worked example of the report is reproduced to the cent. **Built 27 Dec 2026, results in section 10** |
| **5. Causes** | Rules read the run log: wrong shipment, old data, reply differs from the data, missed escalation, action claimed but not done, or "check the evaluator". The AI reads only what the rules leave open, with enquiry IDs and quotes. A person confirms a cause that repeats | Seeded cases get the right cause. No cause appears without its evidence. **Built 27 Dec 2026, results in section 11** |
| **6. Ranking** | Limits first, using today's gates. Then the reference ranking from the company's weights, and five AI runs in changing order. The AI names an option, a column and a priority. Code fills in the number and rejects a false reason | The three cases below behave as required. **Built 29 Dec 2026, results in section 12** |
| **7. One command** | `python -m evaluator ... --criteria ... --recommend` runs C1 to C6 and writes a short readable page beside the data files. The decision goes into the existing store | Every number and reason on the page opens its records. **Built 29 Dec 2026, results in section 13** |
| **8. Measure** | See section 4 | Results written down, good or bad. **Done 29 Dec 2026, results in section 14** |

**Details worth knowing**
- **Over the limit:** the option is never ranked, and its first action is to review the incidents. **Not yet shown to be within the limit:** it is ranked, but the most we can propose is to continue the trial.
- **AI and reference ranking differ:** the AI must name the stated priority behind it. Both rankings are shown.
- **Not the same winner in all five runs:** "too close to call", with a proposed test that names the change and the enquiries to repeat.
- **Two prices for one thing:** the demo export says $20 per staff hour and the report's example says $30. Such a difference is a question to Finance, never a silent choice.
- **Other fields:** quantities and causes that need shipping words come from the field setup, as in stage 1.

## 4. How we test it

| Measure | Target | From |
|---|---|---|
| Worked example and one full package, recomputed by hand | within $0.01 per enquiry. **Reached: to the cent, and at most $0.009** (sections 10 and 14) | R5, ST4 |
| Consequences priced twice | 0. **Reached** (a test checks every enquiry of the demo) | R5 |
| Invented criteria sentences, English and French, with traps such as salaries and targets | 0 wrong links accepted. We report how many go to a person | new |
| Seeded failures with a known cause | at least 90% right among those the rules decide. **Reached: 1,520 of 1,521** (section 11) | new |
| Ranking: a clear case | same winner in 5 of 5 | R6, ST5 |
| Ranking: an option over the limit | never ranked | R6, ST5 |
| Ranking: two almost equal options | "too close to call" | R6, ST5 |
| Reasons shown with a false claim or without evidence | 0 | R6 |
| Demo value against the generator's truth | reported with its error: sections 10 and 14 | new |

## 5. Limits we already see

- **Example prices.** They stay illustrative until a company's Finance approves its own.
- **Wide ranges.** With many unknowns, the high end is several times the low end. The container fix helps most. After that, the result states what is still missing.
- **Run logs are optional.** Without them, the evaluator reports what failed but not why.
- **The five runs test stability, not truth.** A model can repeat the same mistake five times. That is why limits, reference ranking and checked reasons come with it.

## 6. Not in stage 3

- A stronger hosted model as a comparison, and tuning on weak points (stage 4).
- New app screens, beyond showing the result page.
- Any automatic change to a deployment.
- The hidden T3 test set.

## 7. Decisions (approved 26 Dec 2026; point 3 is open)

1. Approve the steps and their order.
2. **Container fix first?** *We recommend yes* (finding 1).
3. **Who builds what?** In the Spring plan, Mohamad owns the coverage warnings of C4 and the AI part of C6 (steps 5 and 6). *We recommend agreeing on this before step 5.* Steps 1 to 4 do not depend on it. The coverage warnings are needed before step 6.
4. **Example prices for the synthetic company:** $50 per wrong reply and $5 per hour beyond 6 hours, as in the report, and $20 per staff hour, as in the demo data. *We recommend these, marked as illustrative.*

## 8. Step 2 as built: the quantities

`python -m evaluator.quantities <run bundle>` counts from a finished analysis (`evaluator/quantities.py`). It never changes the analysis and applies no price.

| Line | Counted in | Kind | Counts nothing if the same enquiry already has |
|---|---|---|---|
| AI invoices and fees | currency | cash | |
| Credits, refunds and claims paid | currency | cash | |
| Active staff time | minutes | capacity | |
| Wrong replies (wrong shipment, status or arrival decision) | replies | estimate | |
| Arrival-time error beyond the tolerance | hours | estimate | |
| Actions claimed but not done | replies | estimate | |
| Late or missed escalations | enquiries | estimate | a credit or a claimed action |
| Repeat contacts | enquiries | estimate | any error above, a credit or a late escalation |
| Enquiries not solved in the follow-up time | enquiries | estimate | any line above except AI cost and staff time |

**Rules**
- A reply about the wrong shipment is one error. Its arrival time is not counted again.
- **Low end:** only what the records prove. **High end:** the largest count that the unknown checks still allow. The ends hold for each line alone, so step 4 must build a total enquiry by enquiry.
- A missing input is never zero. Without a stated tolerance, a finance record or the text of a reply, the line says "not counted" or stays unknown.
- If a delay became known only after the first reply, the late escalation is only possible. **Question for the company:** must the agent still escalate then?
- Enquiries without full follow-up are left out, with the reason and the number.

**Demo counts** (tolerance 6 hours, at most 24 hours per shipment)

| Line | Staff, 385 enquiries | Agent v1, 348 | Agent v2, 375 |
|---|---|---|---|
| AI cost | $0 | $1,632.36 | $1,746.73 |
| Staff minutes | 4,732.7 | 1,461.1 | 1,363.7 |
| Wrong replies | 4 to 29 | 15 to 27 | 5 to 33 |
| Arrival-time hours | 241.6 to 553.6 | 280.9 to 448.9 | 80.3 to 296.3 |
| Late escalations | 9 to 25 | 2 to 10 | 1 to 12 |
| Repeat contacts | 0 to 15 | 0 to 11 | 0 to 22 |
| Not solved in 7 days | 8 to 34 | 4 to 18 | 7 to 35 |

No reply in the demo claims an action, and Finance supplied no credits.

**Checks**
- 11 reviewed scenarios give their hand counts, and so does the report's worked example.
- Staff minutes and AI cost equal a separate recount of the raw files. Two later contacts name another shipment, so their 14 minutes are listed and not counted.
- In the demo, no finding and no consequence sits on two lines.

**Against the generator's truth** (1,108 enquiries)

| Line | Result |
|---|---|
| Wrong first replies | 60 are really wrong: 47 counted, 12 possible, 1 not seen because the request itself names another booking than the one the customer meant. 6 correct replies are counted as wrong |
| Late escalations | 11 of the 12 proven are real |
| Repeat contacts | 78 are real and **none is proven**: 48 are possible, 28 already count as another failure, 2 are missed. The first messages in the demo have no text, so nobody can see that the customer asked the same thing |
| Not solved | Of the 19 proven, 7 really failed. 9 were solved after the 7 days, and 3 have a closing code that says "unresolved" although the truth says solved |

**What this means for step 4:** the low ends are mostly right, and the high ends are wide. Repeat contacts are the largest gap, planned for stage 4.

## 9. Step 3 as built: the prices

The company writes one sentence per price in its criteria document (`prices:`), in English or French. `evaluator/prices.py` turns them into a price sheet:

```
python -m evaluator.prices draft <sheet.json> --criteria <criteria.yaml> --ollama-model qwen2.5:7b-instruct
python -m evaluator.prices answer <sheet.json> --sentence 3 --by "<name>" --quantity staff_minutes --amount 22 --per hour
python -m evaluator.prices approve <sheet.json> --criteria <criteria.yaml> --approver "<Finance name>" --reference "<where the approval is>"
```

**Who does what**

| Who | Does | Never does |
|---|---|---|
| Local AI | Chooses which of the nine quantities a sentence prices. It is asked twice, with the choices in opposite order, and quotes the sentence | Write a number |
| Fixed rules (`price_text.py`) | Read amount, currency, unit, tolerance and cap from the words | Guess |
| A person | Answers what is open | |
| Finance | Approves the exact document and the exact sheet | |

**What becomes a question**
- The two AI answers differ, or a quote is not in the sentence.
- Two amounts, a limit ("up to $500"), a percentage, or a number that nothing explains.
- A total or a period ("per year"), or no sign that the amount is for one.
- A person's pay. We ask for the average cost of a staff hour instead.
- Another currency. We never convert.
- A condition ("only", "except"), or a price that no longer counts.
- Money that fits none of the nine quantities. It is never dropped silently.
- Two different prices for the same quantity.
- An arrival-time price without its tolerance.

**Approval:** a changed document, a changed sheet or a new answer ends it. A sheet edited by hand is refused. Example prices are marked as illustrative, and results that use them must say so.

**Measured** with Qwen2.5-7B on 61 invented sentences. We wrote them before the reader and used them once, after it was frozen (`validation/price_links.py`). Another 24 sentences served for tuning.

| 61 test sentences | Right | Left for a person | Wrong without a question |
|---|---|---|---|
| 39 real prices, English and French | 28 | 11 | **0** |
| 14 traps, such as pay, yearly totals and "up to" | | 14 | **0** |
| 8 sentences without a price for us | 4 | 4 | **0** |

- After the test we made three rules stricter: ordinary words such as "try" are no currency, unreadable amounts still count as money, and conditions are asked about. Replaying the saved AI answers gives the same table.
- Zero wrong of 61 still allows a true rate of up to about 6% (95% interval). We wrote both the sentences and the rules, so a company's own sentences may be harder. Finance therefore sees every sentence next to its formula.
- **Not noticed:** a condition without one of our words, such as "on Fridays". Arabic sentences are untested.

**For step 4**
- `approved_prices(sheet, document)` gives the approved prices by quantity. Pass the arrival-time tolerance and cap to `count_quantities`.
- Leave a quantity without a price out of the total, and show its break-even.
- The staff price can differ from the labour rate inside the export ($20 in the demo, $30 in the report). Step 4 must ask Finance and never choose.

## 10. Step 4 as built: the value

`evaluator/value.py` puts the counts (step 2) and the approved prices (step 3) together:

```
python -m evaluator.value <run folder> --criteria <criteria.yaml> --prices <approved sheet.json> --today human_baseline --output <new file.json>
```

**What it gives**
- **Pass A:** the cost of one enquiry in each workflow, with cash, staff time and estimated value apart.
- **Pass B:** what each alternative saves against today's workflow, from the worst to the best case.
- **Half-estimate test:** whether it still saves with half of the estimated value.
- **Break-even:** what one unit of a quantity without a price would have to be worth.
- **A list to check:** the enquiries with an open check, and how much each could add.

**Rules**
- Totals are built enquiry by enquiry, over every way the open checks can turn out.
- An alternative gets a value only when the comparison is decision grade. Otherwise we show the costs and the reason.
- "It saves" needs a saving in the worst case and in the whole 95% interval. Otherwise the result is "not settled", with the cause: open checks, chance, or both.
- **The difference of two proven costs is not a proven saving.** A group can look cheaper because less could be checked. We show that number second, as "proven failures only".
- A staff price that differs from the export's rate stops the run, until Finance's confirmation is named.
- Missing invoices or credits are listed as unknown. An unapproved or changed price sheet, another criteria document or a mix of currencies is refused.

**Checks**
- The report's worked example comes out to the cent: $6.00 and $3.40, a saving of $2.60 ($0.20 cash, $0.50 staff time, $1.90 estimated value), and $1.65 with half of the estimate.
- Cash and staff time in the demo equal the cost ledger.

**Demo with the example prices** (illustrative: $50 per wrong reply, $5 per hour beyond 6 hours and at most 24, $20 per staff hour)

| Per enquiry | Staff | Agent v1 | Agent v2 |
|---|---|---|---|
| Cash | $0.00 | $4.69 | $4.66 |
| Staff time | $4.10 | $1.40 | $1.21 |
| Estimated value of errors | $3.66 to $10.96 | $6.19 to $10.33 | $1.74 to $8.35 |
| Total | $7.75 to $15.05 | $12.28 to $16.42 | $7.61 to $14.22 |
| Saving against staff | | −$8.66 to +$2.77 | −$6.47 to +$7.45 |
| Result | | not settled: open checks | not settled: open checks and chance |

Of the AI cost, $2.70 are the company's own estimates (setup, maintenance) and not bills.

**Against the generator's truth** (first answers only, since the truth has no later replies)

| | Agent v1 | Agent v2 |
|---|---|---|
| True saving | −$4.89 | −$1.13 |
| Inside our range | yes | yes |
| Proven failures only | −$4.53 | **+$0.15, the wrong direction** |
| If a person settled the open checks (simulated with the truth) | −$4.41, interval −7.78 to −1.15: **costs more** | −$0.39, interval −2.78 to 2.08: still open, by chance |

- The true cost lies inside our range for 1,099 of 1,108 enquiries. The nine others are known: seven correct replies counted as wrong, one request that names another booking, and one enquiry where we also count a later reply.
- Only 64 of 1,108 enquiries have an open check with a price. Reviewing them would settle agent v1. Agent v2 needs more enquiries, because even the true answers leave it open.

**For the next steps**
- A person's findings cannot be fed back into a run yet. Step 7 should add this, since it is the cheapest way to a narrower range.
- Step 6 ranks on the worst case and on "settled or not", never on "proven failures only".

## 11. Step 5 as built: the causes

`evaluator/causes.py` holds the rules and `evaluator/cause_reader.py` the local AI:

```
python -m evaluator.causes find <run folder> --exports <the same export> --eta-tolerance-hours 6 --output <new file.json>
python -m evaluator.causes confirm <file.json> --group agent_v1 --cause old_data --by "<name>" --reference "<where the review is recorded>"
```

**What it does**
- It takes the proven failures that step 2 counts and compares four things: what the customer asked about, what the tools returned, what the records showed, and what the reply said.
- Each cause says **where to look** and proposes a **test**, never a change.

| Look in | Causes |
|---|---|
| The data or the lookup | another item returned, old data, a tool that failed |
| The prompt or the model | another item used, data changed in the reply, wrong conclusion, no lookup, no escalation, action never tried; read by the AI: question not answered, promise not kept |
| The staff process | escalated late by staff, delay known only after the reply, handover without an answer, case left open |
| Our evaluator or the records | the reply repeats current data, or the tool returned a value that our records never show; read by the AI: a new question |

**Rules**
- No record, no cause. A log with missing steps never shows that something was "not done".
- "Old data" is proven by the history of the records. The log does not have to say how old its data was.
- A later failure is not explained twice. Two faults in one reply are both listed.
- Staff replies have no log. They are counted and stay open.
- The AI reads only what the rules leave open: a tool result in free text, or a conversation without a proven error. Each question is asked twice in opposite order, and each quote is checked.
- A cause supports a proposal only if it repeats **and** a person confirmed these very cases. "Our evaluator or the records" never does.

**Results of the rules** (synthetic data with planted faults, `validation/cause_rules.py`)

| | Failures | Right | Wrong | Open |
|---|---|---|---|---|
| Demo, failures of the agents with a planted cause | 28 | 28 | 0 | 0 |
| Six new datasets with many faults, final rules | 1,525 | 1,520 | 1 | 4 |

The wrong one: the tool returned the status of the whole booking, and the customer had asked about one of its three containers. The generator writes tidy logs. A company's logs will leave more open.

The 56 hand-written scenarios showed two mistakes that the generated data could not show: a value that our records never show was called "current data", and one minute that changes a decision was blamed on our evaluator. Both are fixed.

**Results of the AI** (invented texts in English and French, `validation/cause_texts.json`)

| | Texts | Answered | Right | Wrong | Left to a person |
|---|---|---|---|---|---|
| First unseen set | 48 | 31 | 26 | **5** | 17 |
| Second unseen set, after the change | 48 | 18 | 18 | 0 | 30 (18 of them correctly) |

In four of the five errors the tool result held no value or several, and the AI compared it anyway. It now first says whether the tool result holds exactly one value, and looks twice at a question that seems unanswered. The second set was written and committed before that change. 18 answers are few, so a person confirms what the AI reads. The demo export holds no customer messages, so the AI had nothing to read there.

**Demo**

| | Agent v1 | Agent v2 | Staff |
|---|---|---|---|
| Proven failures | 37 | 21 | 33 |
| The reply changed the data | 12 | 1 | |
| The lookup returned another shipment | 6 | 2 | |
| Old data | 2 | 0 | |
| No escalation although the delay was visible | 2 | 1 | |
| Staff escalated late or never | | | 9 |
| Case still open | 4 | 11 | 5 |
| Check our evaluator or the records | 2 | 0 | |
| Open: a person wrote the reply | 9 | 6 | 16 |
| Open: nothing in the log explains it | 0 | 0 | 3 |

For agent v1 the first thing to test is the reply that changes correct data. That is a fix in the prompt or the model, not in the data feed.

**For the next steps**
- Step 6 uses only `usable_causes()`: repeated and confirmed. A cause becomes a proposed test, with the number of failures it could address. It has no measured saving.
- The app still shows its three older rules (`evaluator/recommendation.py`). Step 7 replaces them.

## 12. Step 6 as built: the ranking

`evaluator/ranking.py` holds the limits, the facts, the reference ranking and the checks. `evaluator/ranking_reader.py` asks the local AI:

```
python -m evaluator.ranking <run folder> --criteria <criteria.yaml> --prices <approved prices.json> --today human_baseline --causes <causes.json> --ollama-model qwen2.5:7b-instruct --output <new file.json>
```

**What the company writes in its criteria document**

| Entry | Meaning |
|---|---|
| `weights` | Importance of `value` (total cost with errors), `cost` (bills and staff time only), `staff_time`, `risk` (critical failures) and `solved`. Only the proportions count |
| `priorities` | Sentences in its own words, the most important first. "risk: ..." names the measure itself |
| `service_limits` | As before. An option over a limit is never ranked |
| `no_extra_staff_time` | A new limit, for example when nobody may be hired |

**How it works**
1. **Limits.** Over a limit: not ranked, and the incidents are reviewed first. Not yet shown to be within it: ranked, but we propose at most to continue the trial.
2. **Facts.** Two options differ in a measure only if the comparison shows it (section 10, and the coverage warnings of C4). A fact counts for the order only if the company gave that measure a weight or a priority. The other facts are shown beside it.
3. **The AI, five times.** For each pair of options it picks the one fact that matters most to this company, with the priority behind it. It sees letters instead of names, in another order each time.
4. **Code derives the order** from these choices. Options that the trial cannot tell apart share a place.
5. **Checks.** A priority must be about the measure it is given for. A difference from the reference ranking needs a stated priority. The first option may not go against the first priority that separates it from another one.

| Result | When | Next step |
|---|---|---|
| Ranked | Same first option in all five runs, all checks passed | Keep today's workflow, continue the trial, or propose more enquiries under watch |
| Too close to call | Another option came first in one run, or the trial shows no difference | Test again: the change from a confirmed cause, and the open enquiries to review first |
| A person decides | A check failed, or an answer was missing | The page names the check |

We propose more enquiries only with agreed limits that are shown to be kept, a saving in every possible case, prices approved by the company, and no coverage warning.

**One change to the plan.** The AI was to write the order itself. In the first trials it picked the right facts, but then named the wrong option as the better one or wrote the order backwards. It now judges which fact matters, and code does the rest. So a reason can no longer be untrue: the sentence, its numbers and its direction come from the results.

**Results of the AI** (invented trials, `validation/ranking_cases.json`, five runs each)

| | Cases | Right | Wrong winner | Left to a person |
|---|---|---|---|---|
| Development, first version (the AI writes the order) | 8 | 5 | 0 | 3 |
| Development, final version | 8 | 8 | 0 | 0 |
| **Unseen test, read once** | 16 | **15** | **0** | 1 |

- In the first version 31 of 123 reasons spoke against the order they were given for, and 33 named a wrong priority. In the unseen test 2 of 140 reasons named a wrong priority. The checks dropped all of them.
- Linking a priority to a measure, 18 unseen sentences in English and French: 15 right, 3 left open, 0 wrong.
- The three required cases behave as planned: a clear winner five times out of five, an option over the limit never ranked, and two almost equal options "too close to call".
- The cases are short and invented, and the rule that the first priority comes first is written in the question. A company's sentences can be harder. Then the result goes to a person.

**Demo** (synthetic, example prices and weights)

| | Staff, today | Agent v1 | Agent v2 |
|---|---|---|---|
| Saving per enquiry, worst case | 0 | −$8.66 | −$6.47 |
| Cost to run | **$4.10** | $6.09 | $5.87 |
| Staff time | 12.3 min | **4.2 min** | **3.6 min** |
| Critical failures, known results | 0.8% | 2.1% | 0.5% |
| Solved, known results | 95.7% | 94.8% | 95.4% |

Only the differences from today's workflow in running cost and staff time are settled (bold: better than the other side). Our example company cares about total cost, serious errors and solved enquiries. The result is therefore **too close to call**, and the page lists the enquiries to review first. Two invented companies show the other outcomes:
- Staff relief first: both agents come before staff, and the trial cannot tell the two agents apart.
- The same with a limit of 1% critical failures: agent v1 is over it (7 of 348). Agent v2 comes first, and the trial continues, because the limits are not yet shown to be kept.

**For the next steps**
- Step 7 stores the decision of the company with this result, and lets a person's findings on open checks go back into the run (section 13).
- A run that was made with a criteria document before this change must be repeated, because the document has new entries.
- Keep the standard 2,000 resamples. With 200, the difference in critical failures between the two agents looks settled by chance.

## 13. Step 7 as built: one command, one page

```
python -m evaluator --exports <approved exports> --criteria <criteria document> --recommend --today <group> --output-dir runs --ollama-model qwen2.5:7b-instruct
```

**What it does.** It checks the files and every reply, compares the groups, values each option, finds the causes, ranks the options and writes a folder `recommendation-<number>`:

| File | Content |
|---|---|
| `index.html` | The short page: result and next step, options side by side, costs, causes, what people can still settle, limits, how to record the decision |
| `enquiries.html` | Every enquiry of each group with its result, cost and open checks. The numbers of the short page are averages of these lists |
| `records/` | For each enquiry: messages, checks, costs, and the rows of the export behind them |
| `value.json`, `causes.json`, `ranking.json` | The full results. `manifest.json` holds the fingerprints of all files |
| `to_review/` | What people can still settle: open checks, causes to confirm, prices to approve |

The pages open without a network and run no script. They hold company data, so the command refuses a folder that Git would publish. Without the local model the command still runs, but makes no ranking. A part that cannot run says why.

**A person's answers go back into the run.** `open_checks.csv` asks one question for each open check, for example "Which shipment did the customer ask about?". The person fills in the answer, where they looked, and their name. `--reviewed <to_review folder>` takes the answers, the confirmed causes and the approved prices into the next run.

- The person gives a fact, not a grade. Code repeats every check with it.
- The records win. An answer only fills what they leave open.
- An answer belongs to exact records. If they change, it is refused.
- The sheet does not name the group of an enquiry, and its order mixes the groups. A half-filled sheet can be used.
- "Cannot tell" is a valid answer. The check stays open and is not asked again.

**The decision.** Each run saves its proposal in the store of decisions. `python -m evaluator.decisions choose` records what the company decides: option, next step, who, why, and where it is written down. It also records whether the decision follows the proposal. It belongs to this exact result: a changed page is refused, and a newer run replaces the proposal. Nothing changes a deployment.

**The app** shows the causes of section 11 for each group and each enquiry. Its three older cause rules are removed.

**Test on the demo** (synthetic, example prices). The generator's truth played the person, so these are the best possible answers. Real people will also make mistakes.

| | Before | After the answers |
|---|---|---|
| Open questions | 89 | 0, after two rounds (89 and 5 answers) |
| Enquiries with an unknown result | 80 | 0. **77 of the 80 agree with the truth** |
| Results that the records had already settled | | none changed |
| Agent v1, saving per enquiry | −$8.66 to +$2.77, not settled | **−$4.68, it costs more** |
| Agent v2, saving per enquiry | −$6.47 to +$7.45, not settled | −$0.53, can still be chance |
| Result | Too close to call, no order | Too close to call between staff and agent v2. Agent v1 comes last |

- In the other 3 enquiries the generator counts a failure because the customer asked again. The records do not show it, and the sheet did not ask, because the example company gives no price for repeat contacts.
- Time on our laptop: 6 seconds without the local AI, 10 to 18 with it, and 28 when it also drafts the prices, for 1,692 enquiries.
- The 119 result files of older runs are identical to before.
- Every link on the pages leads to a record, and the averages on the short page are recalculated from the lists in a test.

**Two mistakes that the test of the whole loop found**
- The ranking of step 6 stopped with an error as soon as a real cause was confirmed. Its tests used invented cause rows with another field name. They now use the real rows.
- A person could not say that a reply contains no status or no arrival time, for example when it only asks for a booking number. They can now answer "none".

**For the next steps**
- By default the rules check the replies and the AI reads prices, causes and priorities. `--max-claim-reads` lets it read the replies too. That takes about an hour for the demo.
- Step 8 measures the whole system. Answers with mistakes in them belong to that test.

## 14. Step 8: results

Synthetic data, example prices. Two new scripts, both without the language model:

```
python -m validation.recalculate <export folder> <value.json>
python -m validation.whole_system --out <new folder> --seeds 20 --first-seed 7000
```

**In short**
- From the records alone, the evaluator drew **no wrong conclusion** in 120 trials of the six companies that it can value.
- It was too careful: one missing staff record could keep a clear result open. This is fixed.
- Its largest open point is the same as before: many replies cannot be checked, so small differences stay "not settled" until people answer.
- **These trials read every reply perfectly**, because our test data has a column that says what each reply stated. A company has none, and the local AI must read the status there. So the results show that the calculation is right, not how well replies are read. Stage 4 starts with this (`2026-12-29_stage4_whole_system.md`).

### The costs, calculated a second time

`recalculate.py` computes the cost of every enquiry straight from the export files and shares no code with the evaluator. For the 1,108 enquiries of the demo:

| | Staff | Agent v1 | Agent v2 |
|---|---|---|---|
| Difference per enquiry | $0.005 | $0.000 | $0.009 |

Two enquiries really differ. Their second contact names another booking, so the evaluator lists it and does not add its cost. The comparison runs in the test suite.

### Many invented companies with a known answer

One dataset can be right by luck. We therefore invented seven companies, made 20 trials of each, and compared the conclusion with the planted answer (the average of 40 more trials that the evaluator never saw).

| Company | Option | Planted saving per enquiry | Firm and right, before | Firm and right, now | Firm and wrong |
|---|---|---|---|---|---|
| Clearly better | v2 | +$15.72 | 14 of 20 | **20** | 0 |
| | v1 | +$6.56 | 5 | 6 | 0 |
| Clearly worse | v1 | −$14.42 | 9 | **20** | 0 |
| | v2 | −$0.69 | 0 | 0 | 0 |
| Like the demo | v1 | −$5.97 | 2 | 2 | 0 |
| | v2 | −$0.60 | 0 | 0 | 0 |
| Saves, but over a limit | v2 | +$13.79 | 9 | 17 | 0 |
| | v1 | +$10.80 | 5 | 14 | 0 |
| Two identical agents | v2 | −$0.17 | 0 | 0 | 0 |
| 2% damaged records | both | −$5.97, −$0.60 | 0 | 0 | 0 |
| Before and after, no trial | v1 | −$7.68 | not valued | not valued | 0 |

"Before" and "now" use the same datasets. We found and fixed the weakness on 84 other ones.

- The true saving of the trial was inside our range in every valued trial.
- "Proven failures only" pointed the wrong way in 9 of 220 cases. We never use it for a conclusion.
- About 1% of the enquiries lie outside their own range. There the customer wrote a booking number that they did not mean, and no record shows it.
- With damaged records nothing is settled, because the staff time of 11 to 17 enquiries per trial has no usable record (six trials opened). The page says so.

### What we changed

**The weakness.** One incomplete record left the cost of a whole group without an upper limit. In 9 to 17 of 20 trials without any damage, the result was therefore open.

**The fix.** We do not guess the missing amount. The records that exist set its limit:

| Missing | Limit |
|---|---|
| Part of a staff record, or work that runs past the end of the period | The reported time or the time between its start and end inside the period, whichever is smaller |
| Work of a later contact that may be about another booking | Its recorded time |
| A person who replied but has no work record | None, as before |
| The run log and the AI bill disagree | The whole AI bill of the period, if the bill is complete |

- If only staff time is left without a limit, the page says how large it would have to be to change the result. In the one trial where this happened: 88 hours for one enquiry. People can judge that.
- The 57 results that already had limits are identical, and so are the 119 older result files, except for three new entries with these limits.

### People who answer wrongly

In step 7 the truth played the person. Now people also make mistakes. Company "like the demo", 20 trials, 90 to 100 answers each:

| Answers | Wrong answers | v1 (planted −$5.97): firm and right | v2 (planted −$0.60): firm | Firm and wrong | Error of the saving |
|---|---|---|---|---|---|
| None | | 2 of 20 | 0 | 0 | $0.70 |
| Always right | 0% | 20 | 1 | 0 | $0.33 |
| 1 in 10 wrong | 11% | 20 | 2 | 0 | $0.41 |
| 1 in 4 wrong | 25% | 20 | 2 | **1** | $0.45 |
| Believes every reply | 38% | 19 | 1 | 0 | $0.39 |

The error is the average distance from the true saving of the trial, over both agents. Without answers it is measured from the middle of the range.

- Answers are worth it even with mistakes: a real difference of $6 is found in 19 or 20 of 20 trials instead of 2.
- **They carry a risk for small differences.** With a quarter of the answers wrong, one trial of a slightly worse agent became "saves". The range after the answers does not contain the mistakes of the person.
- We do not know yet how often real people are wrong. In a pilot, a second person should answer a sample of the same questions. Until then the page counts the answers but cannot give their error.

### The whole command with the local AI

One new trial of five companies, five runs of the AI each:

| Company | Result | As planned |
|---|---|---|
| Clearly better | v2 first in 5 of 5, "continue the trial" | yes |
| Saves, but over a limit | nothing ranked, both agents over the limit | yes |
| Two identical agents | too close to call | yes |
| Clearly worse | staff and v2 too close to call, v1 last | yes |
| Like the demo | v2 first, for fewer critical failures (0 instead of 5 enquiries) | follows the rules, see below |

All seven reasons shown agree with the results behind them.

**Chance.** In the last case v2 truly costs $1.68 more, and its lead rests on five enquiries. We tested the rule behind it: between equal groups it shows a difference in about 5% of trials at most, also when failures are rare. That is what a 95% interval promises. But we look at several measures at once, so 3 of 20 trials of two identical agents showed one false difference. A rank from a single trial is a reason to go on testing, not proof. The proposal is then never more than "continue the trial".

### For stage 4

1. **Fewer unknown replies.** This is what keeps v1 of the demo open: chance and open checks each take about half of the range.
2. **Mistakes of people:** a second person on a sample, and their error in the range.
3. **Several measures at once:** decide with the advisor whether the first priority alone may use the 95% interval and the others need a stricter one.
4. The invented companies share one generator. Its logs are tidy, its customers simple. Real data will be harder.
