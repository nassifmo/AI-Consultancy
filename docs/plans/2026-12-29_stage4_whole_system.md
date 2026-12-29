# Plan: stage 4, the whole system on files like a company's

Status: **proposed 29 Dec 2026, waiting for approval.** It builds on stages 1 to 3. All numbers are synthetic.

**Goal:** know how well the whole system works on files that look like a company's, at each data level, and fix the largest weaknesses first.

## 1. What we measured before planning

### Finding 1: our trials read the replies perfectly

In our own test data a column (`claimed_status`) says what each reply stated, and without the AI reader the status check uses it. The 140 trials of stage 3 ran this way. A company has no such column. There the rules read arrival times, and only the local AI can settle a status.

| Replies read by | Wordings | Enquiries | Settled | Unknown |
|---|---|---|---|---|
| Our column | the demo's 10 | 57 | 53 | 4 |
| Local AI | the demo's 10 | 57 | 50, none different | 7 |
| Local AI, CRM-shaped files | varied, written by another model | 20 | 12, of which 1 wrong | **8** |

The three extra unknowns in the second row lack a record of who passed the case on. The AI read those replies correctly. The samples are small, but they show the direction: varied wordings are the real test, and we have only run 20 enquiries of it. The AI needs about 2.3 seconds per enquiry.

### Finding 2: two causes make the result wide

Company "like the demo", 20 trials. Only 5% of the enquiries hold the whole range of the value:

| Cause | Share of the range | What the truth says |
|---|---|---|
| The customer's booking number is not one of their own | **60%** | In 472 of 487 cases it is one character away from exactly one of their bookings, and that was always the one they meant. In 15 cases several fit |
| The containers of a booking are in different states, and the reply names one of them | **37%** | The reply agreed with the newest event in 98% of the cases |
| Everything else | 3% | |

Our generator makes these typing mistakes itself, always with one character. Real mistakes will be less tidy.

### Finding 3: "solved" is too optimistic

Of about 1,290 enquiries per trial that we call solved, 89 truly failed (7%). In 71 of these the customer asked again. We list such contacts only as "possible", because the messages in the demo have no text.

### Finding 4: what each data level allows

Demo, 1,488 enquiries in scope, fixed rules only:

| Files | Arrival time checked | Status |
|---|---|---|
| Level 3, 2 or 1 | 1,218 of 1,265 replies | needs the AI |
| Tracking with the latest status only | **130 of 1,276** | needs the AI |
| Recorded times not confirmed, or no tracking | 0 | not checkable |

Money and logs do not change what can be checked. The tracking history does. This confirms our first question to a company.

### Finding 5: why the 8 enquiries with varied wordings stayed unknown

| Reason | Cases |
|---|---|
| The reply gives a date without an hour ("The ETA is 15 Feb 2026") | 3 |
| Mistyped booking number | 2 |
| The records do not show whether the case was passed on in time | 2 |
| The AI missed the status in the reply | 1 |

## 2. Rules for this stage

- Measure first, then fix, then measure again on **new** seeds.
- A fix must work for any field. What a status means or how a number is written belongs to the field setup or the company's criteria document, not to the core.
- Missing evidence stays unknown. A company can accept a rule that closes a gap. We do not accept it for them.
- One pull request per step. Old results may move only where the step intends it.

## 3. Steps

| Step | Build | Done when |
|---|---|---|
| **1. A test like a real company** | Extend `whole_system.py`: exports in CRM shape, varied wordings, no helper columns, read by the local AI, at each data level. Report wrong verdicts, missed failures, unknowns with their reasons, and time | One table per level, written down **before** any fix |
| **2. Mistyped numbers** | A number that is one character away from exactly one of the customer's own bookings becomes a suggestion for the person who answers. If the company accepts the rule in its criteria document, it counts, marked as derived | No wrong reading on cases built to trick it: two similar bookings, a number of another customer, a booking missing from the files |
| **3. Status of a booking with several containers** | One question in the criteria document: does the booking follow its newest event, its slowest container, or all containers together (today's rule)? | Each choice matches hand cases. Without an answer nothing changes |
| **4. Dates without an hour** | A date counts as the whole day. The error then has a low and a high end, as every other unknown | Hand cases, with time zones and a limit that falls inside the day |
| **5. Customers who ask again** | Give the test customers real follow-up messages. The AI reads whether the second message asks for the same thing, with a quote. Code checks the shipment and the 7 days | Found and falsely found repeats are reported. Target: at least 80% of the 71 per trial, and at most 5% false |
| **6. Measure again** | The test of step 1 on new seeds, also with people who answer wrongly | Before and after side by side. Remaining weaknesses listed by size, each marked as design, model or data. This list starts stage 5 |

**Order.** Step 1 comes first because the other steps were chosen from tidy data. If its table shows a larger weakness, we change the order and say so.

## 4. What we expect, and what can go wrong

- Steps 2 and 3 can remove most of the range, **but only if a company accepts the two rules**. Otherwise people answer those questions, about 90 per trial.
- Chance stays. It is about half of the range today, and only more enquiries reduce it.
- Some customers write the number of another of their own bookings (about 1.5%). No record shows this, so it stays a known error.
- Step 1 is slow: 300 enquiries take about 12 minutes on our laptop. We run fewer trials there, and keep the fast test for everything else.
- Varied wordings come from a model, not from customers. Only a pilot shows the real ones.

## 5. Not in stage 4

- Cross-file defects and memory while writing (T1, Mohamad).
- The labels of the 200 real conversations (stage 2, both of us).
- The hidden test set T3.
- New fields, new screens, and new public data (stages 5 and T6).

## 6. Decisions we need

1. **Mistyped numbers:** suggestion for a person unless the company accepts the rule (our proposal), or counted by default?
2. **A stronger hosted model** on the same synthetic cases, to see whether the local model is the limit: do we want it, and with which spending cap? Our proposal is to decide after step 1. If the local AI is not the cause of the unknowns, we do not need it.
3. **Several measures at once** (section 14 of the stage 3 plan): a question for the advisor. It does not block any step.
