# Plan: stage 2, C1 Intake and C2 Verification

Status: **approved 26 Dec 2026. Steps 1 to 7 are built and step 8 is ready for the labels**, see sections 8 to 15. It builds on stage 1 (`core/field-setup`).

**Goal:** the evaluator reads whole conversations, says clearly what it can and cannot check with the data it was given, and gives useful results even from messages alone.

## 1. What we measured before planning (26 Dec 2026)

**Today's gaps, from the code**
- Only the customer's **first** message is kept. Later customer messages are used to find a reference, then dropped (`pilot/salesforce.py`).
- With CRM data and no tracking, all 45 `tiny` enquiries in scope are "unknown". The result has no other information in it.
- When fixed rules and the AI disagree, nothing is flagged.
- AI-suggested column mapping **already exists** (`pilot/review.py`). It uses column names only, on the local model, and a person applies each suggestion. It needs a starting profile, so it cannot begin from an unknown format.

**Real conversations** (public Customer Support on Twitter set; the original from Kaggle now has send times)

| | Six US airlines | UPS |
|---|---|---|
| Conversations | 85,558 | 15,467 |
| Customer writes again after the first reply | 33% | 25% |

So a first-message reading misses part of the story in a quarter to a third of cases.

**Local model trial.** Qwen2.5-7B read 12 real airline conversations of 4 to 8 messages in two ways:

| | One big question per conversation | Small separate questions |
|---|---|---|
| Quotes that match the text exactly | 31 of 39 | 23 of 24 |
| What the reply did | Often wrong; plain answers called "not answered" | 11 of 12 right |
| Customer requests | Nothing found in 2 conversations with clear complaints | 12 found, about as many missed |
| Time | about 5 s per conversation | about 6 s per conversation |

This is a small trial that we judged by reading, not a measured accuracy. It shows two things: **ask small questions**, and **do not trust the model alone to find requests**, above all complaints without a question mark.

## 2. Design choices

1. **Small questions, not one big one.** Each AI call answers one thing about one message and must return an exact quote. Code puts the answers together.
2. **Two readers for requests.** Fixed rules and the AI each look for a request. Agreement is accepted. Disagreement goes to review.
3. **Three separate results, never mixed.** *Did the reply address the request?* (from messages) · *Was it true?* (needs records) · *Did the problem get solved?* (needs both). Without records, the last two say "not checkable" and the first is still reported.
4. **Asking for details is not an answer, and it is not a failure.** Neither is moving to a private channel. Each is counted by itself, because the rest of the talk may be out of our sight.
5. **Same results where nothing new is supplied.** Exports without the new file must give exactly today's results.

## 3. Steps (one pull request each, in this order)

| Step | What we build | Done when |
|---|---|---|
| **1. Keep the whole conversation** | An optional `messages.csv`: message, conversation, time, sender side, sender kind, text. The Salesforce converter fills it. A small converter does the same for the public set, reading local files only | Every message of every converted case is present once and in order. Old exports give identical results |
| **2. Who sent it** | Sender kind in this order: CRM account type, then a clear statement in the message ("I am a virtual assistant"), otherwise **unknown**. A signature with a first name is recorded as a hint, not proof | Each sender carries its reason. No sender is guessed |
| **3. Data level and questions to the company** | Intake states the level reached (messages only, 1, 2 or 3), what each missing file blocks, and asks: what do the tracking times mean, which files are complete, which accounts are AI | The report opens with "what this data can and cannot show" |
| **4. Conversation reader** | Small questions: does this message ask for something, what topic, what did the next reply do, what was promised. Topics and prompts come from the field setup. Rule/AI disagreements go to a review list with both quotes | Works with the local model on shipping and airline. Every accepted reading has an exact quote |
| **5. Messages-only results** | Topics; answered, asked for details, moved to private or no reply; time to first reply; the customer asking the same thing again; promises with no later message; two replies that contradict each other | A messages-only export gives these results, with unknown counts. Correctness says "not checkable" |
| **6. Disagreement on facts** | When the fixed rules and the AI read a different status or time in the same reply, the reply goes to review instead of one side winning silently | Seeded disagreements all reach review. Changed shipping verdicts are listed one by one |
| **7. Unknown export format** | Build a first mapping from the file list, using the existing suggestion code. Code checks it: IDs unique, times readable, links between files hold. A person approves before use | A renamed synthetic export is mapped, checked and approved without editing code |
| **8. Measure** | See section 4 | Results written down, good or bad |

Steps 1 to 3 need no AI. Step 7 stands alone and could go to a second person.

## 4. How we test it

- **Synthetic conversations with known answers:** follow-up questions, repeated requests, promises kept and not kept, contradictions, complaints without a question. This shows that the logic works.
- **Real messages labelled by people:** 200 conversations drawn at random with a fixed seed, 120 airline and 80 UPS. Of these, 60 are for improving prompts and **140 are kept aside** and used once at the end. The 12 trial conversations are excluded.
- **Two people label separately**, then compare. We report how often they agree, because the evaluator cannot be expected to beat that.
- **Compared with rules alone**, so we see what the AI adds.

| Measure on the 140 | Proposed target |
|---|---|
| Customer requests missed | at most 10% |
| Reply judged the same as the people | at least 85%, and better than rules alone |
| Sent to review | at most 25% |

With 140 conversations a result of 85% carries about ±6 points. A missed target is reported and becomes the first item of stage 4.

This tests **reading only**. It does not show that a reply was true, and it is about public posts, not business emails.

## 5. Limits we already see

- **Speed.** About 6 s per conversation on our laptop, so about 1 h 40 min for 1,000. The reader also stops at 500 reads, about 110 conversations. Step 4 raises that limit and saves finished readings, so a stopped run continues.
- **Most of UPS leaves our view:** support asks to continue by private message or email in 75% of an earlier copy of the UPS set, against 22% in our airline sample. Airline is the better real test.
- **No AI replies in the real set.** It is from 2017, and most replies are signed by people. It tests reading, not AI against human value.
- **Rules for public data:** rows stay on our machines and are never committed. The set is listed as CC BY-NC-SA 4.0.

## 6. Not in stage 2

- Airline replies checked against official flight records. **The missing dates are no longer an obstacle:** 9,141 airline conversations mention a flight number, and in 1,666 of them a later airline reply uses status words. These are pattern counts, so the number that can really be checked is smaller. The flight records for October to December 2017 are a separate download, decided in stage 5.
- New shipping rules, the container fix, C5 and C6, new app screens. Results come through the command line and files.
- The hidden T3 test set is not used.

## 7. Decisions needed

1. Approve the steps and their order.
2. Who labels the 200 conversations? *We recommend Bahaa and Mohamad, separately.* Time the first 10 before planning the rest.
3. Accept or change the targets in section 4.
4. Agree with Mohamad who takes step 7 and who reviews.

## 8. Step 1 result (26 Dec 2026)

- **`messages.csv`** holds message, conversation, time, side, sender kind, sender and text. `evaluator/conversations.py` groups and orders it. If one message cannot be read or placed, its whole conversation is set aside with a reason.
- **Salesforce converter:** every email and chat line is written once, also for cases kept out for review and for mail attached to a linked case. Two chat lines in the same second now keep their order; before, line 10 could come before line 2.
- **Public set:** 95,647 conversations converted on our machine, 81,636 airline and 14,011 UPS. Threads with several customers (about 5%) and a few others are set aside and counted. This is lower than section 1, which also counted those threads.
- **Nothing else changed:** the 119 reference results are the same, and so are all other tables the converter writes.

**Not done in step 1:** company senders in the public set are "unknown" until step 2. No component uses the conversations for a result yet; that starts in step 4.

## 9. Step 2 result (26 Dec 2026)

- **`evaluator/senders.py`** gives each company message a sender and the reason: account type, a direct statement with its quote, or unknown. If account and message disagree, the sender is unknown.
- **The Salesforce converter** no longer sets a case aside because a reply comes from an account missing in the user list. It keeps the reply as "unknown", and its report counts senders by reason.
- **An unknown sender is never read as "not AI" or "not human".** A critical failure or a recovery by an unknown sender now gives "unknown". Before, a recovery would have counted as no human recovery.
- **Old results are unchanged:** all their replies name a sender.

**On 129,330 real company messages**

| Finding | Count |
|---|---|
| A person says so ("I'm not a bot") | 18; all correct when we read them |
| An AI says so | 0 |
| Signed with initials or a name | 92% or more for Delta, UPS, Southwest, Alaska and Virgin America; almost none for American and JetBlue |

We wrote the wording rules while looking at these messages, so the 18 are not an independent test. The AI wording is tested on invented sentences only.

**What this means:** messages almost never show who wrote them. **We must ask the company which accounts are AI**; step 3 makes this an intake question. A statement counts for its own message only, because one account can serve a whole team.

## 10. Step 3 result (26 Dec 2026)

- **`evaluator/data_level.py`** states the level reached (messages only, 1, 2 or 3), eight results with what holds each one back, and three questions for the company. The intake review and the evaluation report both open with it.
- **One missing file removes only the results that need it.** Tests remove nine files one at a time and check this.
- **"Partly" always comes with a count.** For example, the sender is known for 1 of 38,733 Delta messages.
- **The answer about AI accounts is used**, not only recorded. With the senders hidden and the account list supplied, `tiny` gives the same verdicts as before.
- **Old results are unchanged:** 119 reference results are the same, apart from the new statement in the analysis output.

**Limits:** the level describes the data, not the quality of the results. Service rules are part of Level 1 but are not checked here, because they come from the criteria document. An export with messages alone is described but not evaluated until step 5. The questions are answered in the export settings; there is no answer form in the app yet.

## 11. Step 4 result (26 Dec 2026)

**`evaluator/conversation_reader.py`** asks the local model four small questions, one call and one exact quote each:

| Question | Answers | Checked by |
|---|---|---|
| Does this customer message ask for something? | question, request, problem, none | wording rules in English, French and Arabic |
| What about? | the topics of the field setup | topic words of the field setup |
| What did the reply do? | answer, private channel, sent elsewhere, asks for details, none | wording rules; an "answer" may not quote an apology or a question |
| Does the reply promise something? | yes, no | wording rules |

- **Agreement is accepted.** Disagreement, or a quote that is not in the message, goes to a person. If the model does not answer, the message is "unread".
- **A request is followed until it is answered.** When support asks for details and the customer sends them, the next reply is read too.
- **Finished answers are saved**, so a stopped run continues. The limit for this local reader is now 100,000 calls; the older readers keep 500.
- **The 200 conversations for labelling are drawn** (`validation/label_sample.py`) and were left out of all trials. Nine of the 12 earlier trial conversations were found and excluded; three were not found in the converted set.

**Trial on 56 conversations** (44 real, 12 synthetic shipping), read by us, not measured:

| Finding | Detail |
|---|---|
| Speed | about 4 s per short conversation and 7 s per longer one |
| Quotes | every accepted request, topic, action and promise has an exact quote |
| Faults found and fixed | "6:28 PM" read as "private message"; "merci d'envoyer" missed; no choice for "talk to your travel agent" |
| Requests that only the AI saw | nearly all were right, mostly complaints without a question. They still go to review |
| Still weak | sarcasm ("thank you so much for not helping" was read as no request) |

**Two points for step 8.** In the longer conversations about a third of the customer messages went to review, above the 25% target. And "gives an answer" rests on the AI and its quote alone, because no wording rule can confirm it. We tune both on the 60 labelled conversations, not by eye.

The results that use these readings are step 5.

## 12. Step 5 result (26 Dec 2026)

`python -m evaluator --exports <approved exports> --conversations --ollama-model qwen2.5:7b-instruct --output-dir runs` reads every conversation with the local model and writes one report (`evaluator/conversation_results.py`).

| Result | How it is counted |
|---|---|
| What customers write about | requests per topic of the field |
| How each request was handled | answered, moved to a private channel, sent to someone else, asked for details, only an apology, no reply |
| Waiting time | median and 90% point of the first reply and of the answer, in clock time |
| Customer came back | the same issue raised again in the same conversation, after a reply |
| Promises | replies that promise something, and promises with no later message within 7 days |
| Contradictions | never counted; a possible one goes to a person with both quotes |
| Whether a reply was true, a problem solved or a promise kept | "not checkable" |

- **Every rate shows its unknown messages and how far they could move it.** Recent requests stay unknown, because an answer may still come after the end of the data.
- **An export with messages alone can now be approved.** It is refused as an enquiry analysis, with the right command in the message.
- **Customer words stay in two files**, the review list and the saved answers. The report holds counts and message IDs. The command writes only to `runs/` or outside the code folder.
- **Quotes may now differ in spacing around punctuation** ("here ." and "here."). Changed words are still refused.

**Tests:** eight conversations worked out by hand give exactly the expected counts, unknowns, bounds and medians.

**Trial with the local model** on 22 real conversations (120 messages), outside the reserved 200, read by us, not measured:

| Finding | Detail |
|---|---|
| Speed | 218 model calls in about 6 minutes |
| Customer messages sent to review | 24 of 69 (35%); most were real complaints that no wording rule recognised |
| Effect | in the airline part 22 of 38 possible requests stayed unknown, so "answered" was 56%, but could be 24% to 82% |
| Contradictions in real talks | 22 comparisons, 3 flagged, none real |
| Contradictions we wrote ourselves | 5 of 6 found; 2 false alarms in 5 consistent pairs |

**What this means:** the results are complete and honest, but too wide to be useful until fewer messages go to review. That is the first thing to improve on the 60 labelled conversations in step 8. A person's decisions on the review list are not read back yet, and the app shows no conversation results yet; the report is the only view.

## 13. Step 6 result (26 Dec 2026)

**Where one side won silently before:** the AI's reading of the arrival answer was ignored whenever the fixed rules had one. A status that only the rules saw gave "evidence is incomplete", without saying why.

| Case | Now |
|---|---|
| The rules read a time; the AI reads "not given", "not available" or another passage | the arrival check is unknown; a person decides |
| The rules read "status only" or "not available"; the AI reads an estimate | the same |
| One side reads a status that the other does not | the status check cannot pass; both readings are listed |
| The AI is unsure, or the rules find nothing | no disagreement; as before |
| Another fact is wrong and both sides read it the same way | the reply still fails |

Each disagreement is listed with both readings and the AI's quote in `reading_disagreements.csv`, in the result file and in the app.

**Tests:** the AI was made to say the opposite of the rules about the arrival time in 27 scenario replies and 112 demo replies. **All reached a person, and none was called correct.**

**Changed shipping verdicts with the real local model: none.** We replayed 102 saved readings of Qwen2.5-7B over 134 replies, before and after the change. Two replies got a new disagreement label (`RSP-0000013` and `RSP-0000046` in the tiny set); both were already unknown. Our status words do not cover "gated_in" and "gated_out" written with an underscore. We leave this for stage 4, with the other shipping rules.

## 14. Step 7 result (26 Dec 2026)

`python -m pilot propose` drafts a mapping for files in an unknown format, and the app does the same. How it works is in `pilot/README.md`.

**Test:** we wrote the tiny synthetic set (60 requests) in other formats: other file and column names, languages, separators, date styles and category words. The right answer is known.

| Format | Files right at once | Columns right | Wrong columns | Left for a person |
|---|---|---|---|---|
| Our renamed example, names only, no AI | 9 of 9 | all | 0 | 0 |
| Ticket system and DCSA names | 6 of 9 | 72 of 79 (after naming 3 files) | 0 | 7 |
| French names | 7 of 8 | 61 of 65 (after naming 1 file) | 0 | 4 |
| **German names, kept aside while building** | 8 of 8 | 61 of 65 | 0 | 4 |
| German names, demo set (1,692 requests) | 6 of 8 | 65 of 66 (after naming 2 files) | 0 | 1 |
| Names that say nothing (`F01`, `F02`, ...) | 1 wrong file, 1 right, 7 open | stops and asks | - | all |

- **Same records:** in the tests, the ticket-system and German exports were mapped with prepared AI answers and imported. Every mapped value equals the original row.
- **Same verdicts:** the renamed example gives the same verdicts with the proposed mapping as with the reviewed one.
- **What we learned about the model:** asked "what is one row", it chose "AI agent run" for 12 of 17 files. Probably it wanted to write "a booking" and could only pick the choice that starts that way. With a better question it was right in 16 of 17. Asking in two ways leaves the doubtful ones to a person.
- **The one wrong file** shows why the files that the AI named are also put to a person.

**Limits:** one table per file; a file that mixes requests and replies is not split. The formats are our own renamings of synthetic data, so a real export may be harder. Columns of a controlled comparison are added by hand.

## 15. Step 8: ready to label (26 Dec 2026)

**There is no result yet.** The measure needs labels from two people. The pages and the measuring script are built and tested on invented conversations.

| Part | Conversations | Customer messages | Use |
|---|---|---|---|
| Improve | 60 | 105 | Find and fix weak points of the reader |
| Final test | 140 | 207 | Once, at the end |

**Labelling.** Each page opens in a browser and needs no network. For each customer message there are up to three questions:
1. Does it ask for something or report a problem?
2. What is it mainly about?
3. What did the company do about it?

**Order of work:**
1. Bahaa and Mohamad label `improve.html` **separately** and save their files. After 10 conversations the page shows the time per conversation, so we can plan the rest.
2. `label_sheet differences` makes a page with only the questions on which they differ. They decide these together.
3. `label_measure` compares the evaluator with the shared labels. We improve the reader on these 60 only.
4. When the reader is frozen, they label `final_test.html` in the same way, and we measure once.

```
python -m validation.label_sheet differences <first labels> <second labels> <page folder>
python -m validation.label_measure <conversations> <label_sample.json> <first labels> <second labels> --decided <decided labels> --answers <answers.jsonl> --out <result.json>
```

**How we keep the measure honest:**
- The pages do not show what the evaluator thinks.
- The agreement between the two people is counted before they settle their differences.
- The AI leaves hard replies to a person and the rules never do. So we compare the two only on the replies that the AI judged.
- The 95% interval redraws whole conversations, because messages of one conversation belong together.
- The final test is noted when its result is known, and a second run needs a written reason. If the model stops halfway there is no result, and the test is not used up.
- The pages and labels hold real messages and stay outside the repository. The result file holds counts only.
