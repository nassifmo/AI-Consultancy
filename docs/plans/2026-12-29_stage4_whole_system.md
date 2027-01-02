# Plan: stage 4, the whole system on files like a company's

Status: **approved 29 Dec 2026. Step 1 is done; its results are in section 7. The new order of the other steps (section 8) was approved on 30 Dec 2026. Step 2 is built; its results are in section 9. What we leave to a stronger model, and the order from here, is in section 10. All steps are built and measured (sections 11 to 19), except the run with hosted models, which waits for the key and the spending limit (section 17). The final test and what remains are in section 19.** It builds on stages 1 to 3. All numbers are synthetic.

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
2. **A stronger hosted model** on the same synthetic cases, to see whether the local model is the limit. *Decided 1 Jan 2027: yes, through OpenRouter with the $150 of the university (section 10). The spending limit is agreed before the first call.*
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

## 8. New order (approved 30 Dec 2026)

| Step | Build | Size here | Before |
|---|---|---|---|
| **2. Accept every wording, but let nothing pass unchecked** | (a) A status or time in the reply that no check settled keeps the enquiry unknown. (b) A second, separate question to the local AI ("does this sentence say that the container was unloaded?") replaces the English word lists as confirmation. Both answers must agree. (c) The AI marks the time, and code reads the digits and the month name in the language of the message. A date such as 03/04 needs the company's answer. (d) A past event is compared with the record of that event | 1,290 to 493 unknown for a reader without mistakes; 120 unproven "solved"; 17 false alarms | new |
| **3. Dates without an hour** | As planned | 493 to 234 | 4 |
| **4. Contacts that cannot be linked, and cases without a recorded end** | An unlinked follow-up widens the range instead of blocking the comparison. The company is asked how a passed-on case is closed | All money results; about 100 enquiries | new |
| **5. Customers who ask again** | As planned | 63 of 70 missed failures | 5 |
| **6. Mistyped numbers, bookings with several containers** | As planned | 16 and 47 enquiries; more in the value | 2 and 3 |
| **7. Measure again** | New seeds and the second set of wordings, which nobody has used | | 6 |

**A hosted model** (decision 2, see section 10 for what was decided later): not yet. First step 2 asks the local AI smaller questions. If it still misses many statuses then, a hosted model on the same synthetic replies shows whether the model is the limit.

## 9. Step 2: every wording, and nothing unchecked (built 30 Dec 2026)

### How a reply is read now

Example: "Your shipment BKG000101234 sailed from Beirut. We expect it in Rotterdam on 16 March 2026 at 10:00 UTC."

1. **Code finds the times** and reads their digits and month names, in English, French and Arabic (`evaluator/stated_times.py`). It gives an exact moment, or the reason why there is none: no hour, no time zone, day and month could be swapped, "around", a weekday that does not fit.
2. **Code hides what it knows.** The first sentence becomes "Your shipment [shipment] sailed from [port of loading]." The AI needs no geography and cannot mix up numbers.
3. **The AI answers short questions about each sentence** (`evaluator/sentence_reader.py`): which step does it report? What does [time] stand for?
4. **A second question asks to confirm.** "Does the sentence say that the ship has sailed from the port of loading or is at sea?" Only two equal answers count. Every other sentence stays open and goes to a person.
5. **Rules compare with the records**, as before. A past event is compared with its own record.

A new field needs one line of description for each status (`status_meanings`). No word list.

### What an exact word is still good for

The model sometimes gives another answer to the same question in another run. "Has been unloaded in Rotterdam" was once *unloaded* and once *arrived*, and it confirmed both. So an exact word for another status in the sentence still blocks the reading. This caught all 10 such replies of one company in a trial run.

### Results

We used the two companies of step 1 (seed 20000) while building. **The fair test is two new companies** (seed 21000), read once after the code was finished. Every file of level 3:

| | Step 1 | Now, same companies | **Now, new companies** |
|---|---|---|---|
| Enquiries judged | 1,461 | 1,461 | **1,530** |
| Right verdict | 212 (15%) | 769 (53%) | **708 (46%)** |
| Unknown | 1,208 (83%) | 626 (43%) | **757 (49%)** |
| "Solved" with a fact that nobody checked | 120 | 0 | **0** |
| False alarms | 25 | 16 | **16** |
| Missed failures | 16 | 50 | **49** |
| A reader without mistakes, right verdict | 137 | 897 (61%) | **851 (56%)** |

- **The new companies are harder, not read worse.** A reader without mistakes also gets fewer verdicts there: more replies give a date without an hour, and more records leave open whether a case was passed on. The distance between the local AI and that reader is nearly the same (9% of the enquiries in both).
- **Missed failures** rise against step 1 because more enquiries now get a verdict. A reader without mistakes misses them as well. 46 of the 50 and 41 of the 49 are customers who asked again (step 5).
- **Most failures are not found yet.** The new companies have 210 true failures: 12 are found, 49 count as solved and 149 are unknown. In 146 of the 210 the customer asked again. Dates without an hour (step 3) will turn more of the unknown ones into "solved", so a solved rate must not be quoted alone before step 5 is built.

**Causes of the 16 false alarms in the new companies:** in 10 the customer gave another booking number than the shipment they meant (step 6), in 2 the containers of one booking are in different states (step 6), in 2 a correction was filed as a case update, so the earlier wrong reply was judged, and 2 are the Arabic misreading below. In the companies of step 1 that misreading caused 9 of 16.

**What the AI and its checks made of each statement** (first and last reply of each enquiry; right / left open / wrong):

| | Same companies | **New companies** |
|---|---|---|
| Status, English | 1,057 / 36 / 0 | **1,078 / 42 / 0** |
| Status, French | 165 / 55 / 0 | **192 / 63 / 0** |
| Status, Arabic | 151 / 57 / 14 | **165 / 81 / 6** |
| Exact arrival time, all languages | 1,086 / 19 / 0 | **1,095 / 16 / 0** |

- All wrong ones are one Arabic misreading: "has left the terminal" or "has left the port" was read as arrived or unloaded.
- The table leaves out replies that are not about the shipment of the enquiry, or where that is unclear: 32 and 53. Two of them, both English, were read wrong ("has left the terminal" as the departure of the ship).
- The first version of this count showed 6 wrong Arabic statuses instead of 14. It took "arrived" for right whenever the reply also stated an arrival. Now "arrived" must come from that sentence.

**Sentences written by hand** (`validation/reply_sentences.json`), harder than the generated ones. While building: 118 of 132 right, 12 open, 2 wrong. The test part was read once, after the questions were fixed: **68 of 104 right, 31 open, 5 wrong.** So on wording that we did not prepare for, the local AI leaves about 30% open. The checks turn most of its errors into open cases, not all.

**Old results.** 4 of 119 result files changed, all as intended: a reply with a time that nobody had checked is now unknown (scenarios S15, S21, S24 and S27).

## 10. What we leave to a stronger model, and what we build ourselves (1 Jan 2027)

**Decision.** The university funds $150 of credits for hosted models, and we buy them at **OpenRouter**: one account reaches Claude, GPT and larger open models. We stop improving what such a model is expected to do. We keep building what no model can do.

### Who can settle the enquiries that are still open

We took the two companies of step 1 again (seed 20000, 1,461 enquiries). 626 stay unknown after step 2. We compared the local AI with a reader that makes no mistakes, and then with one that also knows what to do with a date without an hour.

| The enquiry would be settled by | Enquiries | Share |
|---|---|---|
| **A better model** | **130** | 21% |
| **Our own rule for dates without an hour** | **265** | 42% |
| **Neither:** the records, the company's rules or the message leave it open | **231** | 37% |

- Of the 130, 54 are Arabic, 42 English and 34 French. Arabic and French together are 30% of the enquiries.
- Of the 231, 127 wait for the records of a passed-on case, 47 ask about containers in different states, 41 need the company's limit for a time difference, and 16 do not show which shipment is meant.
- A better model would also remove 9 of our 16 false alarms, all from one Arabic misreading. It would not find the 50 failures that we miss: in 46 of them the customer asked again later.

**The new companies confirm the shares** (seed 21000, 757 of 1,530 still open): a better model 154 (20%), dates without an hour 310 (41%), neither 293 (39%). **They do not confirm the gain in false alarms:** there a better model removes 2 of 16, because the other 14 have other causes (section 9).

### What we expect from a stronger model

| Evidence | Result | What it says for us |
|---|---|---|
| Arabic knowledge test, [Qwen2.5 report](https://arxiv.org/abs/2412.15115), tables 13 and 14 | Qwen2.5-7B (ours) 59.8, 14B 66.8, 32B 70.4, 72B 72.4 | Size alone closes much of the gap in Arabic |
| Following instructions in several languages, same tables | 7B 74.9, 72B 87.0 | Fewer answers that our checks refuse |
| [Claude documentation](https://platform.claude.com/docs/en/build-with-claude/multilingual-support): score in a language as a share of the English score | Haiku 5.5: Arabic 96.6%, French 97.7%. Opus 5.6: 99.2% in both | Arabic and French should be nearly as good as English |

These are general knowledge tests by the makers of the models, not our task. So this is an **expectation, and we measure it once before we rely on it.** We write down now what would confirm it, on the same two companies:

1. At least 110 of the 130 enquiries get settled.
2. No more wrong readings than the local AI has (14 of 1,535 statuses, 0 of 1,105 exact times).
3. At least 7 of the 9 false alarms disappear.

If a model misses these marks, the work it was meant to replace comes back on the list.

### What we stop, and what we keep

| We stop working on | Because a stronger model should do it |
|---|---|
| The wording of our questions about a status or a time | 130 open enquiries, 9 false alarms |
| Causes that the AI leaves open | 10 of 18 answerable texts |
| Prices with conditions in unusual words | 28 of 39 prices complete |
| Sarcasm, and complaints without a question | Seen in the stage 2 trial |
| The speed of reading | 7 seconds per enquiry on our laptop |

**The checks stay.** Two equal answers, exact quotes, digits read by code, rules for the verdict: a stronger model makes fewer mistakes, not none, and a company must be able to follow each verdict.

**Company data does not change.** Hosted models see invented or public data only. For a company's own messages there are three ways, and the company decides together with us:

1. The local model that we have, with more enquiries left open.
2. A larger open model on a stronger machine of the university or the company. This is why the comparison includes open models.
3. A hosted model, only if the company allows it in writing. This would change rule 1 of `AGENTS.md`, so the team and the advisor must agree first.

### New order

The order of section 8 already aims at what no model can fix, so it stays. Two things are added.

| Step | What | Settles |
|---|---|---|
| **3. Dates without an hour** (built, section 11) | As planned | 265 enquiries expected, 221 settled |
| **3c. Limit for wrong arrival times** (built, section 12) | The company states from how many hours on a wrong time counts as failed | 86 enquiries, all failures that we did not find before |
| **3b. Hosted comparison** (connection built, section 17; waits for the key and the limit) | Connect OpenRouter, ask the same short questions, first on the 104 test sentences, then on the two companies. Models: one small and one strong closed model, one large open model. Expected cost about $1 to $30 per model; the limit is agreed before the first call | Whether the 130 can be left to the model |
| **4. Contacts that cannot be linked, cases without a recorded end** (built, section 13) | As planned | 127 enquiries expected, 103 and 132 settled; every option now has a value |
| **5. Customers who ask again** (built, section 14) | As planned | 46 of 50 missed failures expected. On the new files 195 of 326 failures are found instead of 104, and 44 count as solved instead of 138 |
| **6. Mistyped numbers, several containers** (built, section 15) | As planned. Also: is a question about the whole booking the same as one about its container? | 63 enquiries and 45 missed repeats expected. 123 enquiries settled; 163 of 188 repeats found instead of 132 |
| **6b. Several measures at once** (built, section 16) | The report settles it: one main measure, and wider intervals for the others | Trials with identical agents that show a false difference: 3 of 100 instead of 13 |
| **7. Measure again** (done with the local reader, section 19) | New seeds, second set of wordings, local and hosted reader side by side | Done with the local reader: 75% right with the frozen code, 81% after four fixes. The hosted reader waits for a key |

## 11. Step 3: dates without an hour (built 1 Jan 2027)

**The rule.** "She arrives on 16 March" counts as the whole day, from midnight to midnight. So the error has a low and a high end, as every other unknown:

| The reply says | The record says | Result |
|---|---|---|
| 16 March | 16 March, 10:00 | Right |
| 17 March | 16 March, 10:00 | Wrong by 14 to 38 hours |
| 15 March | 16 March, 10:00 | Wrong by 10 to 34 hours |

- **Which midnight?** A date can mean the day at the port or the day in UTC. The company says which, in its criteria document (`dates_in: local` or `UTC`). Until it does, a date is right or wrong only if both give the same answer. Otherwise it stays unknown, and the reason names the question. Without the answer, the ends of an error cover both days (in the second row, for Rotterdam: 13 to 38 hours).
- **A limit inside the day stays open.** If the customer needs to know "before or after 11:00", a date cannot tell. If the whole day is after the limit, it can.
- **Prices use both ends.** With 6 accepted hours, "10 to 34 hours" is priced as 4 to 28 hours, up to the company's cap.
- **Past events** ("the ship arrived on 5 March") follow the same rule. A date and an exact time on that day are one statement, not two.
- A person may answer an open check with a date alone.
- "Around 16 March", "early March" and "next week" stay unknown.

### Results

The same four companies and the same saved readings as in step 2, so nothing but the rule changed. The rule was written after we had seen the counts of these companies, so this is not a test on unseen data. That is step 7.

| | Seed 20000, before | Now | Seed 21000, before | **Now** |
|---|---|---|---|---|
| Enquiries judged | 1,461 | 1,461 | 1,530 | **1,530** |
| Right verdict | 769 (53%) | 977 (67%) | 708 (46%) | **940 (61%)** |
| Unknown | 626 (43%) | 405 (28%) | 757 (49%) | **504 (33%)** |
| False alarms | 16 | 16 | 16 | **16** |
| Missed failures | 50 | 63 | 49 | **70** |
| "Solved" with a fact that nobody checked | 0 | 0 | 0 | **0** |
| Right, if the company does not say which day it means | | 942 | | **911** |
| Right, for a reader without mistakes | 897 | 1,142 (78%) | 851 | **1,128 (74%)** |

- **The dates were read well.** Of 699 dates in first replies, 682 were read right, 17 were left open (all Arabic) and none was wrong.
- **The rule made no false alarm.** All 474 enquiries that changed went from unknown to "solved": 440 rightly, 34 wrongly.
- **The 34 wrong ones are not wrong dates.** In 29 the customer asked again (step 5). In 3 a wrong first reply was corrected later, in 1 the reply is about another shipment (step 6), and in 1 the day is right and only the hour, which the customer never saw, is wrong.
- **Corrected replies:** our evaluator judges the last answer, the answer key the first one. Corrections with an exact time get the same verdict (8 of 11 count as solved), so this is not about dates. The wrong first reply still counts as a wrong reply in C3.
- **Old results:** all 119 files are the same, apart from the fingerprint of the program.

### What we found on the way: one answer of the company would find most failures

Step 3 found no new failure, although 16 replies give a date that is wrong by more than 20 hours. The reason is older than this step: **a proven wrong arrival time has a price, but it never makes an enquiry "failed".** Nobody has told us from how many hours on it should.

| Open enquiries whose last reply is wrong by more than 6 hours | Seed 20000 | Seed 21000 |
|---|---|---|
| Number | 38 | 48 |
| Truly failed | 38 | 48 |
| Failures found now | 11 of 162 | 12 of 210 |
| Failures found with the company's limit, at most | **49 of 162** | **60 of 210** |

**Proposal, step 3c** (approved and built, section 12): one new entry in the criteria document, "a reply whose arrival time is wrong by more than … hours counts as failed". Empty means not stated, and then nothing changes. It needs no AI and no new data. It decides what "failed" means, so the company must answer it.

## 12. Step 3c: from how many hours on does a wrong arrival time count as failed? (built 1 Jan 2027)

**The rule.** The criteria document has one new entry, `eta_failed_after_hours`. A reply whose arrival time is wrong by more than this fails, and the enquiry with it if this is the last reply.

- **Empty means not stated.** Then nothing changes: the result stays unknown. The result page now says how many enquiries wait only for this answer (12 in the demo), and the sheet of open checks names it as the reason.
- **Only what is proven counts.** For a date without an hour we use the low end of the error. "17 March" against a record of 16 March 10:00 is wrong by at least 14 hours, so a limit of 6 hours fails it and a limit of 24 does not.
- **Small differences stay open.** Between the accepted difference (`eta_tolerance_seconds`) and the limit, the company has said neither "fine" nor "failed".
- **It holds for every reply**, also when the customer only asked "before or after 11:00" and got the right side.
- **No double price.** The hours of error are already on their own line. The enquiry then does not count again as "not solved".
- It is a failure, but not one of the company's critical failures.

### Results

The same four companies and saved readings as in step 3. The limit is 6 hours, the number in the same companies' price sentence.

| | Seed 20000, step 3 | Now | Seed 21000, step 3 | **Now** |
|---|---|---|---|---|
| **Failures found** | 11 of 162 | 49 of 162 | 12 of 210 | **60 of 210** |
| Failures still unknown | 88 | 50 | 128 | **80** |
| Failures counted as solved | 63 | 63 | 70 | **70** |
| Right verdict | 977 (67%) | 1,015 (69%) | 940 (61%) | **988 (65%)** |
| Unknown | 405 (28%) | 367 (25%) | 504 (33%) | **456 (30%)** |
| False alarms | 16 | 16 | 16 | **16** |

**Another limit finds another number.** Failures that the limit adds:

| Limit | 2 hours | 6 hours | 12 hours | 24 hours | 48 hours |
|---|---|---|---|---|---|
| Seed 20000 | 40 | 38 | 35 | 23 | 0 |
| Seed 21000 | 50 | 48 | 48 | 26 | 0 |

- **What this does not show.** Our answer key calls every wrong arrival time a failure, also one of 3 hours. So "no new false alarm" shows that the errors were read and calculated correctly. It does not show that 6 hours is the right limit. Only the company can say that.
- The generator makes errors of up to about two days, and most are larger than 12 hours. Real errors can be spread differently.
- **Most failures are still not found:** 150 of 210. In 111 of these the customer asked again, which is step 5.
- **Old results:** 112 of 119 files are the same. In the other 7 no verdict and no number changed, only the explanation of an open reply (and the fingerprint of the program).

## 13. Step 4: cases, contacts without a group, and replies that only ask (built 1 Jan 2027)

Three things kept results open although the records, or one answer of the company, can settle them.

### 1. What the words in a case mean

A CRM shows "escalated" and "closed". It does not say whether "escalated" means "passed to the team that solves it", or whether the request was settled when the case closed. In our companies 6 to 13 closed cases each ended because the customer could not be reached, and they look like all the others.

- **The company explains its words** in the criteria document (`cases`), in three lists: `passed_on`, `solved`, `not_solved`. A status, a queue or a closing code can be named. Capital letters do not matter, and a word has one meaning only.
- **Empty means not stated.** The result stays unknown, and the page names the words and the number of enquiries that wait for them.
- **An unexplained word is never proof.** A case with the status "Forwarded" used to count as never passed on. Now it stays open until the company has named its words for passing on. From then on its other words mean something else.
- **"Solved" and later "closed" are one ending**, because many systems close a solved case by themselves.

### 2. A delay that is recorded after the right answer

About 50 enquiries were answered rightly and had no open case, but a delay was recorded days later. We waited for a case that nobody had a reason to open. Now the enquiry is done when its last answer is right and its cases are closed. If the answer was wrong, or a case was still open, the later delay still counts.

### 3. Contacts without a group

Two to four contacts per company blocked every comparison, because they are not on the list of groups. All were follow-ups with a missing or mistyped number.

- **They widen the result instead.** Such a contact may belong to every earlier enquiry of the same customer that is still in its follow-up time. There it can be a repeat, a wrong reply or a cost, always as "possible", never as proven. Nobody links it by a guess.
- **What still blocks:** a contact that was assigned when it came in (then the list itself is incomplete), a contact without an earlier enquiry, and so many of them that the planned split of the groups could be wrong.
- **Lists with first contacts only** are normal. A later contact about the same shipment now takes the group of the first one. We removed all follow-ups from the lists of the four companies, and every verdict stayed the same.

### 4. Replies that only ask

"Please send us your booking number" was counted as possibly wrong, for $50 and up to 24 hours of error. With these replies the range of a value was about 102 dollars wide per enquiry. A reply that is labelled as a question back to the customer now counts as stating nothing, but only if the fixed rules see no number, time, status or action in it, **and** the local AI gives two equal answers for each sentence: it states no status, and it is only polite or asks for information. "Your container has arrived. Please send us your number" stays open. Our first version reused an older question, which also accepts an expected time. "We will have it delivered tomorrow" passed. The new question refused all 14 sentences that we wrote to hide a fact, in three languages. It is strict: an unusual polite sentence can keep a reply open.

### Results

The same four companies and saved readings, with the limit of 6 hours. "Words explained" means: escalated = passed on, closed = solved.

| | Seed 20000, step 3c | Without the answer | Words explained | Seed 21000, step 3c | Without the answer | **Words explained** |
|---|---|---|---|---|---|---|
| Right verdict | 1,015 (69%) | 1,035 (71%) | 1,087 (74%) | 988 (65%) | 1,015 (66%) | **1,073 (70%)** |
| Unknown | 367 (25%) | 344 (24%) | 264 (18%) | 456 (30%) | 426 (28%) | **324 (21%)** |
| False alarms | 16 | 16 | 16 | 16 | 16 | **16** |
| Failures found | 49 of 162 | 49 | 48 | 60 of 210 | 60 | **59** |
| Failures counted as solved | 63 | 66 | 79 | 70 | 73 | **90** |
| Failures shown as still open | 0 | 0 | 12 | 0 | 0 | **19** |

- **Fewer unknowns also show more failures as solved.** There are 36 new ones. In 21 the customer asked again, which is step 5. In others the case was passed on after the time limit, or the promised update did not come. The result marks those as late or missed, and the value counts late ones, but by our rule a late case can still end as solved.
- **"Closed means solved" is not always true**, so this answer costs some accuracy. If a company has a closing code for "no answer from the customer", it can name it under `not_solved`.

**Money.** All three comparisons are now valid in all four companies, so each of the 8 options has a value.

| Option | True saving per enquiry | Proven only | Worst to best case |
|---|---|---|---|
| As in the demo, 20000: v1, v2 | −4.08, −1.10 | −5.57, −1.39 | −17.2 to 10.2, −10.8 to 14.4 |
| As in the demo, 21000: v1, v2 | −5.11, 0.40 | −5.30, −1.83 | −19.9 to 13.3, −13.9 to 16.8 |
| Clearly better, 20000: v1, v2 | 5.21, 13.19 | 4.26, 11.04 | −13.5 to 19.7, −0.7 to 26.5 |
| Clearly better, 21000: v1, v2 | 9.48, 16.56 | 8.45, 15.54 | −8.2 to 25.7, 1.5 to 32.7 |

- **All 8 true savings lie inside the range**, and the range is 30 dollars wide on average instead of 102.
- **The ranges are still too wide for a decision.** With the local AI no option is settled. With a reader without mistakes both clearly better v2 agents are ("saves"), and the average range is 16 dollars wide. So better reading would remove about half of the width. People's answers to the open checks narrow it too; they are not in these numbers.
- The true cost of an enquiry lies outside its range in 30 of 2,271 enquiries (1%). Most of these customers gave the number of another shipment (step 6).
- **No accident elsewhere:** 35 trials with a known answer (`validation/whole_system.py`, seeds 7000 to 7004) give exactly the same results as before. Of the 119 old result files 109 are the same. In the others, 21 verdicts of the demo changed from unknown to solved (rule 2): 19 agree with the answer key, and in 2 the customer asked again.

### Limits of this test

- We wrote the companies and also their answer to the question about the words. A real company may use ten statuses and different ones per team.
- The companies use only four texts that ask for a number. In each new wording the local AI has to answer two short questions per sentence.

## 14. Step 5: customers who ask again (built 1 Jan 2027)

The Fall report counts an enquiry as solved only if the customer made no repeat contact on the same issue inside seven days. Our code knew the later contacts, but it could rarely tell whether they ask for the same thing, and then it kept "solved".

### The rules

For each later contact of the same customer about the same shipment inside seven days (`evaluator/asked_again.py`):

1. **Does it ask for the same thing?** The word rules and the local AI compare both messages. The AI needs two separate answers that agree. If it contradicts the rules, or if it denies a request that the topic label of the contact names, the question stays open.
2. **Did the records hold anything new since the answer?** Code compares the status and the expected arrival at both moments. If nothing changed, the answer did not settle the request, and the contact counts.
3. **After news the company decides** (`repeat_counts_after_news` in the criteria document). Empty means not stated: the result stays unknown, and the page says how many enquiries wait for it.

"I am still waiting", or asking again before a right answer came, always counts. **If nobody can judge a later contact, the enquiry is now unknown, not solved.** A person can answer it in the sheet of open checks.

### The test files

Until now every later message in our invented companies asked the same again. Now about 70% do, 20% ask for something else (a document, a price) and 10% only thank or inform. These shares are our assumption. The answer key follows: a contact that asks for something else is no repeat. The companies, seeds and replies are the same as before, but the later messages are new. **So the numbers below cannot be compared with section 13.** We ran the code of step 4 on the new files to get a fair comparison.

### Results

Local AI, words of the cases explained, limit of 6 hours, asking again after news counts.

| | Seed 20000, before | **After** | Seed 21000, before | **After** |
|---|---|---|---|---|
| Right verdict | 1,084 of 1,435 (76%) | **1,117 (78%)** | 1,057 of 1,492 (71%) | **1,107 (74%)** |
| Unknown | 260 (18%) | **271 (19%)** | 316 (21%) | **316 (21%)** |
| Failures found | 46 of 138 | **85** | 58 of 188 | **110** |
| Failures counted as solved | 62 | **18** | 76 | **26** |
| Failures shown as still open | 10 | **10** | 19 | **19** |
| False alarms | 16 | **16** | 16 | **16** |

**How many repeats are found.** We aimed for at least 80% found and at most 5% false.

| True repeats in the four companies | 188 | |
|---|---|---|
| **Found** | **132 (70%)** | The aim of 80% is **not** reached |
| Open: one message names a container, the other the whole booking | 27 | Step 6 |
| Not seen: the customer gave another number than the shipment they meant, or none | 18 | Step 6 |
| Open: the two messages could not be compared with certainty | 10 | A stronger model finds 7 |
| Not seen for another reason | 1 | |

- **Found but false: 2 of 134 (1.5%).** In both, the customer had given the number of another of their own shipments (step 6).
- **Where the records show that both messages are about the same shipment, 132 of 143 are found (92%).** The other 45 need step 6, not better reading.
- **A reader without mistakes finds 139.** So a stronger model adds little here.

**What the company's answer about news changes** (all four companies together):

| Answer | Failures found, of 326 | Counted as solved | Unknown |
|---|---|---|---|
| It counts | 195 | 44 | 587 |
| Empty | 163 | 44 | 619 |
| It does not count | 163 | 65 | 598 |

Our answer key counts every repeat, also after news, so "it counts" looks best here by design. A company may see it differently.

**Money.** All 8 true savings still lie inside their range, and the ranges keep their width (about 30 dollars per enquiry, 16 with a reader without mistakes). A possible repeat already had a possible price, so this step improves the verdicts and not the value.

**No accident elsewhere.** 35 trials with a known answer (`validation/whole_system.py`, seeds 7000 to 7004) give exactly the same results. Of the 119 old result files 112 are the same. In the demo 60 enquiries changed from solved to unknown, and the answer key calls all 60 failed. There the first messages have no text, so nobody can compare them. **So the demo now shows a coverage warning:** 13.2% of the human group and 10.7% of agent v2 are unknown, above our limit of 10%, and the decision view asks for the missing records first. In the scenarios S17 and S18 only the reason of a repeat is described in more detail.

### What we found on the way

Our first measurement found 119 repeats. In many of the others both contacts named the right shipment. For some of them staff had noted the shipment only minutes after the message, and our code looked at the moment of the message. That is right when we judge a reply, because staff could not know more at that time. It is wrong when we decide afterwards what two messages were about. Now the link uses everything that is known at the evaluation date, and 13 more repeats are found.

### Limits of this test

- The later messages are short texts that we wrote ourselves, and we built the questions for the AI on the same set of wordings. **The fair test comes in step 7**, with new seeds and the second set, which we have not used.
- "Nothing new" means that the tracking records show no other status and no other arrival time. A company may know more, for example from a phone call.
- An impatient customer who asks again after a right answer makes the enquiry a failed one. This follows the report's definition. It holds for staff and AI alike, so it does not favour a group.

## 15. Step 6: mistyped numbers and bookings with several containers (built 2 Jan 2027)

After step 5 many enquiries were open for a reason that no reader can remove: the customer's number names no shipment of theirs, or the containers of a booking are in different states. Only the company knows how to treat both. So we ask it once, and code applies the answer to every enquiry.

### Three new questions to the company

All three are entries of the criteria document. Empty means not stated: the result stays unknown, and the page says how many enquiries wait for the answer.

| Entry | Question | Effect |
|---|---|---|
| `mistyped_numbers` | May we read a number that is one typing mistake away from exactly one shipment of this customer as that shipment? | The checks run on that shipment, and the result names the number that we read |
| `status_if_units_differ` | The containers of a booking are in different states. Which one gives its status: the newest event, or the container furthest behind? | The status of the booking can be checked |
| `unit_then_whole_is_repeat` | A customer asks about one container, and later the same about the whole booking. Does this count as asking again? | The later contact counts or not |

The other way round needs no answer: who asks about the whole booking asks about each of its containers.

### When a number is not read as mistyped

One typing mistake is one character changed, missing or added, or two neighbours swapped. The rule stays out if

- two shipments of the customer fit,
- the number belongs to another customer, because then it is a real number,
- the list of shipments is not complete, because the right one may be missing,
- staff later confirmed another number, or the number has fewer than six characters.

**A number that we read never proves that a reply is about the wrong shipment.** The customer may have meant the shipment of the reply after all, so the result stays unknown. Without the company's answer the possible shipments are only a hint for the person who looks it up.

### A question for a person

Sometimes a reply is about another shipment of the same customer than the number they gave. Either the customer gave the wrong number or the reply is wrong, and no record shows which. It still counts as failed, as before. Now the sheet of open checks asks a person which shipment was meant (`meant_item`), and the answer corrects the result.

### The test files

The generator knew one typing mistake only: one digit of a booking number changed. Now also digits are missing, doubled or swapped, 30% of the wrong numbers are container numbers, and one in ten has two mistakes. The shares are our assumption. Everything else is the same as in section 14. The converter dropped numbers with a missing or extra digit; it now keeps them.

### Results

Same four companies and the same settings as in section 14. "Before" is the code of step 5 on the new files. "After" has the three answers: yes, the newest event, yes.

| | Seed 20000, before | **After** | Seed 21000, before | **After** |
|---|---|---|---|---|
| Right verdict | 1,117 of 1,435 (78%) | **1,172 (82%)** | 1,107 of 1,492 (74%) | **1,169 (78%)** |
| Unknown | 271 (19%) | **211 (15%)** | 316 (21%) | **253 (17%)** |
| Failures found | 85 of 138 | **95** | 110 of 188 | **126** |
| Failures counted as solved | 18 | **18** | 26 | **27** |
| Failures shown as still open | 10 | **10** | 19 | **19** |
| False alarms | 16 | **21** | 16 | **16** |
| Right, for a reader without mistakes | 1,289 (90%) | **1,355 (94%)** | 1,304 (87%) | **1,380 (92%)** |

- **Repeats: 163 of 188 are found (87%) instead of 132.** The aim of 80% is reached. 4 of 167 are false (2.4%, aim at most 5%). In all four the customer had named another of their own shipments.
- **Mistyped numbers: all 68 numbers that the rule read were read rightly.** It left 18 open: 13 happen to be the number of another customer, and 5 have two mistakes.
- **Containers: with a reader without mistakes the answer settles 90 enquiries, and all 90 are right.**
- **5 new false alarms.** In 2 the customer named another of their own shipments on the phone. In 3 the local AI read the Arabic "has left the port" as arrived or unloaded. Before, these enquiries were open because of the containers. A stronger model should read them.
- **Money.** All 8 true savings lie inside their range. The ranges are narrower: about 24 dollars per enquiry instead of 30, and 9 instead of 16 for a reader without mistakes. With that reader agent v2 saves money in both "clearly better" companies, as before. With the local AI no option is decided yet.

**The answer on containers must come from the company.** With the other answer (the container furthest behind) 83 right replies of the same companies count as failures. Our invented company describes a booking by its newest event, so "newest" is right here by design. This is why there is no default.

**How risky is the rule on mistyped numbers?** We took each shipment out of the files in turn, while the files still claimed to be complete. Then 313 of 6,595 right numbers (5%) would be read as another shipment of the same customer. Our invented booking numbers are consecutive, which makes this more likely than with real ones. Our advice to a company: say yes only if the shipment file is complete.

**No accident elsewhere.** 35 trials with a known answer give exactly the same results. When simulated people also answer the new question (10 trials), a few more enquiries have the right cost (99.2% and 99.4% instead of 98.9% and 99.0% if they are always right). The average error of the saving stays small (0.3 to 0.4 dollars, before 0.2 to 0.5). Of the 119 old result files 112 are the same. In the others results now name the possible shipment and say where containers differ, and one enquiry of the demo changed from solved to unknown: a later number of the same customer fits two shipments, and one of them is the shipment of the first enquiry.

### Limits of this test

- We do not know how often customers of a real company mistype a number, or how. The pilot will show it.
- Later messages of our generator that ask the same again always name the booking. So questions about a container after a container are rare in these files.
- A customer who names another of their own shipments still looks like a wrong reply until a person looks it up.

## 16. Step 6b: one main measure (built 2 Jan 2027)

We compare five measures: solved enquiries, right first answers, critical failures, staff time and cost. Each one had a 95% interval, so each one is wrong by chance in up to 5 of 100 trials. Together they are wrong far more often.

**The rule is the one of the report (Section 3.2.4).** The company names one main measure before it sees any result. That measure keeps the 95% interval. Each of the four others needs a 98.75% interval before its difference counts.

- The main measure is `outcome` in the criteria document (solved enquiries, or right first answers). A run without a criteria document uses solved enquiries.
- Every result states its own confidence, and the page says the rule in one sentence.
- A decision that rests on another measure than the main one stays open. Otherwise a person could pick the measure after seeing the results.
- The saving in money keeps its 95% interval. It is a result of its own, and its range already includes the worst case of everything unknown.

### Results

100 new trials with two identical agents, so every difference is false:

| | Before | Now |
|---|---|---|
| Trials with at least one false interval | 19 | **6** |
| Trials in which the page names a false difference | 13 | **3** |
| False savings in money | 0 | 0 |

**The price is sensitivity.** In 20 trials of the demo world the differences are real. The page still names the lower risk of agent v2 against v1 in 18 trials instead of 20, the lower risk of staff against v1 in 13 instead of 17, and the lower cost of v2 against v1 in 4 instead of 7. Large differences (staff time and cost against staff) are named in all 20, as before. A company that cares most about another measure should name it, or plan more enquiries.

Of the 119 old result files one changes, the demo with its comparisons. Its estimates are the same, its intervals are wider, and one conclusion moves from "a person must judge" to "not settled".

## 17. Step 3b: the connection to hosted models (built 2 Jan 2027)

Everything for the comparison is ready except the key and the amount that may be spent. The guide is `docs/HOSTED_MODELS.md`.

- **One connection for every reader** (`evaluator/openrouter.py`). Only the place where a question goes changes. Every check on an answer stays.
- **Only synthetic data.** The connection refuses everything else in code, also the criteria document of a company.
- **A hard limit in dollars**, for all models and runs together. Every answer is kept, so nothing is paid twice.
- **Questions in rounds.** The evaluation notes all open questions, and they are asked at the same time. Two to five rounds are enough, so a company takes minutes instead of 90.
- **One command compares the models** (`validation/compare_models.py`). Without a limit it only shows the expected cost. It checks the marks of section 10 by itself.
- **The one-command run** (`--recommend`) takes `--hosted-model` and `--spend-up-to` as well.

### How we tested it without a key

- The tests use a small copy of the service on our own computer. It also answers too late, too expensively, in the wrong form and not at all.
- **The rounds change nothing.** We gave the saved answers of the local model through the rounds: all 2,927 verdicts of the four companies of step 6 are the same.
- All six components ran on the demo through the copy. A second run asked nothing and gave the same result folder.
- The tests found one weakness in our limit: a provider that charges more than announced could pass it with the questions on their way. Now the first such answer stops the run.

- Reading the code once more, as the person who pays, showed four more: it stopped too early near the limit, one text refused by a filter ended the whole run, it gave up too soon on a busy service, and questions that never left the computer counted at full price. All four are fixed and tested.

**Not tested:** a real answer of OpenRouter. The first real run should be the short tests with one small model, which cost a few cents.

## 18. The whole command on files like a company's (2 Jan 2027)

Until now we measured the parts on realistic files and ran the whole command only on the tidy demo. Running the command on realistic files showed three errors, all fixed:

| Error | When | Now |
|---|---|---|
| `--recommend` stopped while it wrote the sheet of open checks | In all four companies of step 6: each has 24 to 47 contacts about which nobody can say what was asked | Such a contact has no checks to ask about |
| The Comparison view of the app stopped | Files without groups | It says why there is nothing to compare |
| The page named a hosted model as "local AI on this computer" | With `--hosted-model` | It says where the model ran |

### A first page from the minimum data

A company that sends only CRM records and tracking has no groups, so nothing can be compared. The command used to end there. Now all enquiries form one group (`evaluator/one_group.py`): the page shows how many were solved, what the errors cost, why they happened and what people can settle. It says that this is not the worth of the AI agent, and what a comparison needs.

With the saved readings of the local AI, four companies, compared with the truth:

| Company | Enquiries | Truly solved | Our rate | Our range |
|---|---|---|---|---|
| like the demo, 20000 | 502 | 92.8% | 93.2% | 79.5% to 94.2% |
| clearly better agent, 20000 | 511 | 86.7% | 86.4% | 70.8% to 88.9% |
| like the demo, 21000 | 531 | 89.1% | 90.0% | 74.4% to 91.7% |
| clearly better agent, 21000 | 508 | 84.3% | 84.0% | 69.1% to 86.8% |

The costs of staff and AI are "not known" there, never zero. An enquiry whose own records are missing no longer shows "at most 0.00" on its page.

**Status codes in replies** (`gated_in`) are now read like "gated in". On our old results this changes 80 enquiries, all of them with the scripted stand-in for the AI, which does not know the word. With the real local AI, 12 of 12 checked replies give the same result as before.

## 19. Step 7: the final test (2 Jan 2027)

**Question.** How good is the whole system on companies, seeds and wordings that nobody used while building it?

**Set-up.** The code was frozen at `1a2e18f` before the test. Two new invented companies (seed 40000: "like the demo" and "clearly better agent"), 1,414 enquiries, and the second set of wordings for replies and later messages, which we had never used. The reader is the local AI. A frozen copy of the code produced the numbers below. While it was still reading the second company, we corrected the errors of the first one in the main code.

### The result with the frozen code

| | Like the demo | Clearly better agent | **Both** | Four earlier companies (step 6) |
|---|---|---|---|---|
| Right verdict | 535 of 705 (76%) | 526 of 709 (74%) | **1,061 of 1,414 (75%)** | 2,341 of 2,927 (80%) |
| Unknown | 100 (14%) | 115 (16%) | **215 (15%)** | 464 (16%) |
| False alarms | 47 | 48 | **95** | 37 |
| Failures found | 45 of 70 | 71 of 101 | **116 of 171** | 221 of 326 |
| Failures counted as solved | 9 | 11 | **20** | 45 |
| Right, for a reader without mistakes | 643 (91%) | 644 (91%) | **1,287 (91%)** | 2,735 (93%) |
| False alarms of that reader | 17 | 17 | **34** | 23 |

**On new companies and new wordings 75% of the verdicts are right, 5 points fewer than before. The share of unknown results held. What grew are the false alarms: from 1.3% to 6.7% of the enquiries. More than half of them have one cause, the first row of the next table.**

**The share of solved enquiries.** In both companies the true share lay above our range:

| | True share | Our rate and range, frozen code | After the fixes |
|---|---|---|---|
| Like the demo | 90.1% | 82.5% (70.8% to 85.0%) | 88.2% (77.2% to 89.6%) |
| Clearly better agent | 85.8% | 78.5% (65.7% to 81.9%) | 85.1% (72.6% to 87.3%) |

**The range covers unknown results, not wrong ones.** A false alarm moves the whole range down. After the fixes one company is still half a point outside. In the four earlier companies the true share was always inside. The page now says this beside its table.

**The value in money.** The true saving was inside our range in all four cases (two agents in two companies), and no wrong conclusion was firm. But nothing was settled either, because the ranges are 42 to 53 dollars wide. For a reader without mistakes they are 10 to 14 dollars wide, and one of the four savings is settled, rightly. With the fixed code they are 41 to 51, and 13 to 16 dollars, and none is settled.

**The whole command** ran on both companies, with groups (level 3) and without (level 1). Each run gave its page.

### What the test showed, and what we changed

Each of these is a rule of logic or of records, not a wording. None needs a better model.

| What we saw | Size in the new companies | Now |
|---|---|---|
| The AI reads an announced arrival ("our system shows arrival on 30 January", sent on 1 January) as "has arrived" | 100 enquiries changed: 55 of the 95 false alarms are gone, and 89 more verdicts are right | No step can have happened at a time that lies ahead. Code already reads the date, so it refuses the answer |
| Staff answer about another shipment of the customer, after an answer about the one that the customer named | 11 enquiries: 10 were truly solved, 1 had failed | Two answers of the company contradict each other, and no record says which is right. Unknown, and a person is asked which shipment was meant |
| A message of staff in an open case counted as an answer only in wordings that our lists knew | 5 enquiries | It counts if the AI or the lists find a status, an action or a time in it |
| A delay that was over still asked for an escalation, because the arrival was recorded late | 1 enquiry | A later step of the same container at the destination proves the arrival |

**After these changes** (no longer a fair test, because we had seen the errors):

| | New companies | Four earlier companies |
|---|---|---|
| Right verdict | 1,061 of 1,414 (75%) → **1,148 (81%)** | 2,341 (80%) → **2,406 (82%)** |
| Unknown | 215 (15%) → **192 (14%)** | 464 (16%) → **405 (14%)** |
| False alarms | 95 → **28** | 37 → **27** |
| Failures found | 116 of 171 → **112 of 171** | 221 → **218** of 326 |
| Failures counted as solved | 20 → **23** | 45 → **49** |

**The second company is the better check of these changes**, because nobody had looked at it when they were made: its right verdicts rise from 526 to 570 of 709 (80%), and its false alarms fall from 48 to 13. It shares most customer questions and all wordings with the first one, so it is not a second fair test.

Both directions are shown on purpose: a few failures are now found less often. In three of them staff sent the right time 20 to 36 hours after a wrong one. We say "solved, and the first answer was wrong"; our answer key says "failed". That is question 14 to the company.

**Old results.** Of the 119 result files 116 are the same. In the three files of the demo 13 enquiries changed: 12 from failed to unknown, all 12 of them truly solved, and 1 that no longer claims a missed escalation. With this, the demo shows +1.0 point among the known results (true: +0.7), before −0.9.

### The calculation, tested on 140 new datasets with a known answer

Seeds 42000 to 42019, seven invented companies, with our own column for the content of each reply. This tests the calculation and not the reading.

| | Frozen code | Fixed code |
|---|---|---|
| Firm conclusions that were wrong | **0** | **0** |
| True saving inside our range | always | always |
| Large true differences (14 to 17 dollars) that we settle | 60 of 60 | 58 of 60 |
| Medium ones (6 to 11 dollars) | 21 of 60 | 18 of 60 |
| Average width of the range | 9 dollars | 10 to 11 dollars |
| Costs of single enquiries inside their own range | 21,843 of 22,093 | 21,858 of 22,093 |

The fixed code is a little more careful. Where staff named another shipment it no longer decides, so it settles 5 cases of 120 fewer. Once people answer the open checks, the result is the same as before.

### What is still wrong, and why

**Two thirds of the unknown results come from the small local model: a reader without mistakes leaves 61 open instead of 192.**

| Why unknown | Local AI | Reader without mistakes |
|---|---|---|
| The reading of the reply: its status, its arrival time, or nothing could be read | 140 | 5 |
| Whether a delay was passed on in time | 30 | 32 |
| Which shipment the customer asked about | 17 | 21 |
| Other | 5 | 3 |
| **Together** | **192** | **61** |

| The 28 false alarms that are left | Number | Ours to fix? |
|---|---|---|
| The customer named another shipment than the one they meant | 9 | No record shows it |
| The reply is wrong for the container that the customer named, and right for the booking | 7 | No, this is a right finding |
| The customer asked for the same thing again within 7 days | 6 | No, our answer key counts it as a new enquiry |
| A misread status | 5 | The model |
| The reply names another shipment | 1 | No record shows which one was meant |

**Failures that count as solved.** In the four earlier companies 49 of 326. 34 of them are shown by another measure: in 19 the first answer was wrong and a later one right, in 15 a delay was passed on late. In 11 no record shows that the customer meant another shipment. 4 have other causes. So this number depends mostly on what the company calls solved. In the two new companies it is 23 of 171: 12 are shown by another measure, 9 have another shipment that no record shows, and 2 have other causes.

### What the answers of a company are worth

We took away one answer of the company at a time and counted what becomes unknown (`validation/company_answers.py`, the four earlier companies, local AI, 2,960 enquiries).

| Missing answer | Became unknown | Failures found (of 326) |
|---|---|---|
| None | 0 | 218 |
| The words of its case records | 158 | 231 |
| Which container gives the status of a booking | 76 | 217 |
| Dates in local time or in UTC | 69 | 218 |
| From how many hours on a wrong time counts as failed | 49 | 169 |
| Asking again after news | 38 | 180 |
| Mistyped numbers | 27 | 209 |
| The whole booking after one container | 18 | 202 |
| **All seven** | **445** | **98** |

- **Seven short answers settle more than a better reader.** A reader without mistakes would settle 320 more enquiries than the local AI.
- The order of day and month is not in the table, because it changes what the AI is shown. For a reader without mistakes 144 enquiries depend on it.
- Without the case words 13 more failures are found. Our invented company writes "closed" also when it could not reach the customer, so some unsolved cases count as solved once "closed" means solved. A separate closing code would help.

The questions for a company are now ordered by this effect (`docs/COMPANY_DATA_PROFILE.md`, section 6).

### Stage 5: design, model or data?

| What remains | Cause | What we do |
|---|---|---|
| Sentences left open or misread, mostly in French and Arabic; wide ranges of the value | The **model** | The comparison with hosted models (step 3b). No more tuning for the small model |
| The customer names another shipment than the one they mean | The **records** hold nothing | A person answers `meant_item`. We ask a company how often this happens |
| A wrong first answer that was put right, a delay passed on late | The **company's definition** of solved | Question 14 |
| Wrong results that no range covers | The **model**, and no check by people yet | The next piece that no model can replace: a person checks a random sample of settled enquiries, and the share of wrong ones goes beside the range |
| Real messages are less tidy than ours | The **data** | The 200 labelled public conversations, then a pilot |
| Logs, cases and bills of one generator | The **data** | Only a pilot can show it |

**Airline messages with US flight records: not now.** They were the first candidate for more data. The records hold final times only, not what was known when a reply was sent, and that is what our main check needs. They would test the reading of messages only, and the 200 labelled conversations do that already. We come back to them for the second field (T6).

### Limits of this test

- The two new companies share one seed. Most questions of their customers are the same, while shipments and replies differ. They count as less than two independent tests.
- All companies come from one generator, and the second set of wordings was written by us as well. A real company will be harder.
- The replies use few different sentences, so one misread sentence counts many times. In the enquiries that we judge, 87 replies are the same French or Arabic request for a booking number. The local AI does not see that it is only a request (it does in English), so each of the 87 counts as a reply that may be wrong. This is the main reason why the ranges of the value are about twice as wide as in the four earlier companies.
- The answer key calls every wrong arrival time a failure, and describes a booking by its newest event.
