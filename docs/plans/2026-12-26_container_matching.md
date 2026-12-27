# Plan: container matching

Status: **built 26 Dec 2026** as step 1 of stage 3, see section 8. All numbers are synthetic.

## 1. Two different problems

| | Evaluator (this plan) | AI agent under test (later) |
|---|---|---|
| Problem | The evaluator mishandles bookings with several containers | The demo agent answers about the wrong shipment |
| Effect | Good replies are marked unknown or failed | Customers get wrong information |
| In the report | Not described | "Fix container matching and run a targeted retest" (Section 5.4) |

We found the evaluator problem while planning the report's fix. It comes first: a retest of the agent is only as good as the evaluator that scores it.

## 2. What goes wrong

**A. The customer names a container and the reply names only its booking.** If the booking has several containers, the evaluator refuses to link the two, so the result is unknown. The code is `_identity` in `evaluator/replies.py`.

**B. The customer names the booking.** The evaluator ignores all events recorded per container (gated in, loaded, discharged, gated out). It then sees an older status and marks a correct reply as **contradicted**. The code is `_scoped` and `snapshot` in `evaluator/tracking.py`. This is the more serious one, because it reports failures that did not happen.

## 3. Size of the problem

We tried both rules in a temporary copy, on the demo dataset (1,488 in-scope enquiries, rules only) and compared with the generator's truth.

| Demo dataset | Today | With both rules |
|---|---|---|
| Unknown | 311 | 122 |
| Marked failed | 129 | 29 |
| of which truly resolved (false failures) | 112 | 18 |
| True failures marked failed | 17 | 11 |
| True failures marked resolved | 59 | 78 |

On 323 converted CRM enquiries, unknown fell from 105 to 76 and false failures from 19 to 6. That run used a stand-in reader, so it tests the rules and not the language model. All 572 tests run against the trial passed; the screen, intake-audit and CRM conversion tests were not part of it.

**The cost is real.** Of 289 newly resolved cases, 270 are right and 19 are wrong:
- 16 of the 19 have a later repeat contact that the evaluator did not count.
- 2 had a wrong first answer that a later update put right.
- 1 missed a required action.

In 6 of the 9 true failures we would stop flagging, the reply was correct at the time and the failure was the repeat contact, so today's "failed" is right by accident.

## 4. Proposed rules

**Rule A.** Accept a reply that names only the booking when the customer named one of its containers, if:
- the booking is the right one and the reply names no other container or shipment;
- the reply is still checked against the records of **the container the customer asked about**;
- the result says "matched at booking level", so a reviewer can see it.

**Rule B.** For a question about a booking with several containers:
- if every container has the same latest status, use it;
- if they differ, or the container list is incomplete, the status is **unknown**, never contradicted.

A reply that names a different container stays a critical failure, as in scenario S32.

## 5. Steps

1. Add test scenarios first: same status, mixed status, sibling container, incomplete list, and a reply that names only the booking. Existing reviewed fixtures stay unchanged.
2. Add rule B, then rule A, each as its own commit.
3. Count the repeat contacts behind the 16 wrong cases. If a small fix is enough, include it; otherwise plan it separately.
4. Run the full suite and the comparison in section 3 again, then with the real local reader on `tiny`.
5. Update `EVALUATOR_GRADING.md`, `RULES_FOR_REVIEW.md`, `AGENTS.md` and the decisions log, and open a pull request.

**Done when**
- all tests pass, with S32 still critical;
- demo unknowns are at most 130 and false failures at most 20;
- each newly resolved case that is truly failed is explained.

## 6. Decisions needed

1. **Rule A:** accept booking-level replies, checked against the requested container? *We recommend yes.*
2. **Rule B, mixed containers:** unknown, or accept if the reply matches any container? *We recommend unknown. A reply such as "discharged" is misleading if one container is still on board.*
3. **Report results:** the Fall figures (+8.9 points and the others) used today's rules. We recommend keeping them as the Fall record and reporting new figures in Spring.

## 7. One sentence in the report to check

Section 5.4 says six of Agent v1's seven critical failures "picked the wrong container in a multi-container booking". In the demo dataset rebuilt on 26 Dec, the six replies with an identity failure name a **different booking**, and in one of them the customer's booking has a single container:

`ENQ-000024`, `ENQ-000248`, `ENQ-000768`, `ENQ-000854`, `ENQ-000907`, `ENQ-001305`

The conclusion, a data-lookup fix and a retest, still holds. The accurate wording is "answered about a different shipment".

## 8. Result (26 Dec 2026)

Both rules are built, and the targets are met.

| Demo dataset (1,488 in-scope enquiries, rules only) | Before | After | Target |
|---|---|---|---|
| Unknown | 311 | **122** | at most 130 |
| Marked failed | 129 | 29 | |
| of which truly resolved (false failures) | 112 | **18** | at most 20 |
| First replies marked wrong that were correct | 105 | 9 | |
| Correct first replies confirmed | 1,043 | 1,338 | |
| True failures marked failed | 17 | 11 | |
| True failures marked resolved | 59 | 78 | |

**The 19 newly resolved cases that truly failed**
- **16 have a later repeat contact.** It is not counted because the first enquiry has no message text in this dataset (1,596 of 1,692 enquiries have none). The evaluator cannot tell whether both contacts ask for the same thing, so it does not guess. A small change to the matching of the references was tried and changed nothing. The solution is customer messages in the test data, which belongs to stage 4.
- **2 had a wrong first arrival time** and a later correct update. The first reply still shows the wrong time.
- **1 was escalated too late.** The evaluator shows the missed deadline as its own check, but still counts the enquiry as solved.

**The 18 false failures that remain**
- **15 are customers who gave another booking number than the one they meant.** A person answered about the right one, but the exports hold no correction, so the evaluator sees a reply about a different shipment.
- **3 asked about one container.** The reply gave a status that the records of that container do not support: one was not gated in yet, and two were already released. The generator judges by the last event of the whole booking.

**Effect on the comparison of the groups**

| First version of the agent against people | Before | After | Truth |
|---|---|---|---|
| Gain in solved enquiries | +8.9 points | +3.4 points | +0.7 points |
| 95% interval | 2.5 to 15.2 | −1.3 to 8.0 | |
| Unknown, people / agent | 27.3% / 17.8% | 9.6% / 5.2% | |

The earlier gain came mostly from uneven unknown results. It is now closer to the truth, and the interval includes zero. The Fall figures stay as the Fall record.

**With the real local reader** (`tiny`, 45 in-scope enquiries, Qwen2.5-7B): correctly solved rose from 29 to 34, unknown fell from 12 to 9 and false failures from 2 to 0. Nothing newly fails.

**What companies must send.** A question about a whole booking needs the complete container list and the events of every container in it. Without the list it stays unknown. `docs/COMPANY_DATA_PROFILE.md` now asks for this.
