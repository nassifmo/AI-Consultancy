# Plan: stage 4, the whole system on files like a company's

Status: **approved 29 Dec 2026. Step 1 is done (30 Dec 2026); its results are in section 7 and change the order of the other steps (section 8, waiting for approval).** It builds on stages 1 to 3. All numbers are synthetic.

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

## 7. Results of step 1 (30 Dec 2026, written before any fix)

**Test.** Two invented companies (like the demo, and one with a clearly better agent; seed 20000), 3,277 customer cases. Each company is written as a CRM would export it: replies in many wordings in English, French and Arabic, no helper column. Our converter reads the files and the local AI reads the messages. 1,610 cases are phone calls and the topic of 16 stayed unclear, so they are not judged. 1,461 enquiries are in scope, of which 162 truly failed.

```
python -m validation.company_files --out <new folder> --readings <file>
```

### Verdicts at each data level

| Files | Replies read by | Right | False alarm | Missed failure | Unknown |
|---|---|---|---|---|---|
| Level 3, every file | Fixed rules only | 44 | 6 | 1 | 1,410 (97%) |
| **Level 3, every file** | **Local AI** | **212** | **25** | **16** | **1,208 (83%)** |
| Level 3, only what we ask for | Local AI | 206 | 25 | 16 | 1,214 (83%) |
| Level 2, no money | Local AI | 206 | 25 | 16 | 1,214 (83%) |
| Level 1, no groups | Local AI | 206 | 25 | 16 | 1,214 (83%) |
| Level 1, latest tracking only | Local AI | 44 | 25 | 6 | 1,386 (95%) |
| Level 3, every file | Our own columns, as in stage 3 | 1,151 | 6 | 70 | 219 (15%) |

The other 15 enquiries of the last row are passed-on cases that are still open. The reading takes 7 seconds per enquiry in scope on our laptop, not the 2.3 of Finding 1.

### Weakness 1: our own checks refuse correct readings

We also measured a reader that makes no mistakes, and then put parts of each reply into our own plain wording:

| What the checks would accept from a reader without mistakes | Unknown | Right |
|---|---|---|
| Today's rules | 1,290 (88%) | 137 |
| Any wording of a status | 1,192 | 230 |
| Any way to write an exact time | 1,083 | 349 |
| Both | 493 (34%) | 904 |
| Both, and dates without an hour | 234 (16%) | 1,151 |

- **Statuses:** a status counts only if known English words stand beside it. "Is already on the water" and every French or Arabic sentence are refused.
- **Times:** only "15 March at 10:00 UTC" and the ISO format with its offset are understood. "February 07, 2026 at 03:00 UTC", "2026-02-04 13:00 UTC" and all other languages are refused.
- Of the 433 French and Arabic enquiries, only 2 got a right verdict.

A better model alone cannot help here. This is larger than everything in steps 2 to 5.

### Weakness 2: "solved" although a stated fact was never checked

**In 120 of the 216 enquiries that we call solved with the AI, the reply states a fact that no check settled:** 94 arrival times and 26 statuses. Example: "We expect it in Singapore on 2026-01-14 22:00 UTC", when the customer asked only for the status. The AI did not report the time, our rules did not know the wording, and nothing noticed the gap. Fixed rules alone have the same hole (39 of 39). 9 of the 120 truly failed. This breaks our own rule that missing evidence is unknown.

### Weakness 3: a past event is read as today's status

"Unloading is finished. It arrived on 22 January." is true, but the check compares "arrived" with today's status and reports an error. A reader without mistakes gets 24 false alarms this way and only 6 to 7 without such sentences. With the AI, some false alarms have another cause: it took "has left the terminal" for the departure of the ship, and the word "left" confirmed it. Six more come from customers who named another of their bookings; no record shows that.

### Weakness 4: the local AI misses statuses

| Language | Replies with a status | Right | Missed | Refused | Wrong |
|---|---|---|---|---|---|
| English | 1,125 | 735 (65%) | 305 | 40 | 45 |
| French | 234 | 161 (69%) | 52 | 7 | 14 |
| Arabic | 232 | 134 (58%) | 64 | 19 | 15 |
| Together | 1,591 | 1,030 (65%) | 421 (26%) | 66 (4%) | 74 (5%) |

It mostly misses plain sentences such as "Your shipment sailed from Jeddah". Today our checks hide this. Once they accept more, the reader becomes the limit.

### Weakness 5: a few contacts block the whole comparison

In both companies no option gets a value in money, not even with our own columns. Two follow-ups in one company and three in the other have a missing or mistyped number, so nobody can link them to the first contact. They then look like enquiries without a group, and the comparison is blocked for all.

### Smaller findings

- **What remains after all reading problems** (234 enquiries, those with one reason only): whether a case was passed on in time, or how it ended, is not in the records (101), the containers are in different states (47), the importance of a time difference is open (42), and the shipment is unclear (16).
- **Missed failures:** 63 of 70 are customers who asked again.
- **No records, but a cost of 0:** if the staff or AI records of an enquiry are missing, its own page shows a cost of 0 to 0. The total of the group is right. The true cost then lies outside the shown range: 104 enquiries at "only what we ask for", 199 at "no money".
- **Level 1:** `--recommend` stops, because no file names a group. The page should show the checks and say what is missing.
- **19 enquiries of other topics** were judged as status questions.

### Corrected on the way

- The converter left out phone calls and unclear cases. They now stay as `not_judged`: no verdict, but their staff time, AI use and repeated contacts count.
- Groups, AI runs, working time and bills did not pass through the converter at all. They do now.
- The local reader stopped after 500 replies. That limit protects a hosted budget, so it now applies to hosted models only.

### Limits of this test

The wordings, the shares of the languages (70% English, 15% French, 15% Arabic) and the 25% of dates without an hour are our assumptions. The sizes above depend on them; the causes do not. Two companies and one seed are enough to find large weaknesses, not to measure small ones.

## 8. Proposed new order

| Step | Build | Size here | Before |
|---|---|---|---|
| **2. Accept every wording, but let nothing pass unchecked** | (a) A status or time in the reply that no check settled keeps the enquiry unknown. (b) A second, separate question to the local AI ("does this sentence say that the container was unloaded?") replaces the English word lists as confirmation. Both answers must agree. (c) The AI marks the time, and code reads the digits and the month name in the language of the message. A date such as 03/04 needs the company's answer. (d) A past event is compared with the record of that event | 1,290 to 493 unknown for a reader without mistakes; 120 unproven "solved"; 17 false alarms | new |
| **3. Dates without an hour** | As planned | 493 to 234 | 4 |
| **4. Contacts that cannot be linked, and cases without a recorded end** | An unlinked follow-up widens the range instead of blocking the comparison. The company is asked how a passed-on case is closed | All money results; about 100 enquiries | new |
| **5. Customers who ask again** | As planned | 63 of 70 missed failures | 5 |
| **6. Mistyped numbers, bookings with several containers** | As planned | 16 and 47 enquiries; more in the value | 2 and 3 |
| **7. Measure again** | New seeds and the second set of wordings, which nobody has used | | 6 |

**A hosted model** (decision 2): not yet. First step 2 asks the local AI smaller questions. If it still misses many statuses then, a hosted model on the same synthetic replies shows whether the model is the limit.
