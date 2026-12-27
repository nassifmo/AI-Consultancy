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
| **4. Value** | Pass A for today's workflow and pass B for each alternative: low and high cost, the three kinds of money, the half-estimate test, and a break-even where a price is missing | The worked example of the report is reproduced to the cent |
| **5. Causes** | Rules read the run log: wrong shipment, old data, reply differs from the data, missed escalation, action claimed but not done, or "check the evaluator". The AI reads only what the rules leave open, with enquiry IDs and quotes. A person confirms a cause that repeats | Seeded cases get the right cause. No cause appears without its evidence |
| **6. Ranking** | Limits first, using today's gates. Then the reference ranking from the company's weights, and five AI runs in changing order. The AI names an option, a column and a priority. Code fills in the number and rejects a false reason | The three cases below behave as required |
| **7. One command** | `python -m evaluator ... --criteria ... --recommend` runs C1 to C6 and writes a short readable page beside the data files. The decision goes into the existing store | Every number and reason on the page opens its records |
| **8. Measure** | See section 4 | Results written down, good or bad |

**Details worth knowing**
- **Over the limit:** the option is never ranked, and its first action is to review the incidents. **Not yet shown to be within the limit:** it is ranked, but the most we can propose is to continue the trial.
- **AI and reference ranking differ:** the AI must name the stated priority behind it. Both rankings are shown.
- **Not the same winner in all five runs:** "too close to call", with a proposed test that names the change and the enquiries to repeat.
- **Two prices for one thing:** the demo export says $20 per staff hour and the report's example says $30. Such a difference is a question to Finance, never a silent choice.
- **Other fields:** quantities and causes that need shipping words come from the field setup, as in stage 1.

## 4. How we test it

| Measure | Target | From |
|---|---|---|
| Worked example and one full package, recomputed by hand | within $0.01 per enquiry | R5, ST4 |
| Consequences priced twice | 0 | R5 |
| Invented criteria sentences, English and French, with traps such as salaries and targets | 0 wrong links accepted. We report how many go to a person | new |
| Seeded failures with a known cause | at least 90% right among those the rules decide | new |
| Ranking: a clear case | same winner in 5 of 5 | R6, ST5 |
| Ranking: an option over the limit | never ranked | R6, ST5 |
| Ranking: two almost equal options | "too close to call" | R6, ST5 |
| Reasons shown with a false claim or without evidence | 0 | R6 |
| Demo value against the generator's truth | reported with its error | new |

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
