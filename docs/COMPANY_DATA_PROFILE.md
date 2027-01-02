# Company data profile: what we can realistically ask for

Status: proposal, 24 Dec 2026. Agreed so far: CRM records plus shipment tracking history are the minimum; everything else is optional.
The "likely to share" ratings are **our judgment from the company's side, not evidence**. Confirm them with CMA CGM and at least one other company before relying on them.

## 1. The rule

Ask only for data that (a) the company already records, (b) its owner can export without new work, and (c) we need for a stated result.
A missing optional file removes a result; it never blocks the others and is never filled with a guess.

## 2. How a company will look at each request

| Data | Already recorded? | Likely to share? | What will worry them | What we ask for instead |
|---|---|---|---|---|
| Customer messages and sent replies | Yes, in the CRM or helpdesk | Medium | Names, contacts and shipment details inside free text; customer contracts | 30-50 consecutive enquiries first, de-identified by the company, kept on our machines, read only by a local model, deleted on an agreed date |
| Case opened, closed, escalated, reassigned | Usually; field history may be off or expired | High | Little | Case list plus whatever history is switched on |
| Booking and container references | Yes | Medium to high | Shows who ships what | Consistent codes in place of real references, applied to messages and tracking alike |
| Tracking events with **event time and recorded time** | Event time yes; past revisions uncertain | High if kept | Export effort | Full event history for every container of the sampled bookings, with the complete container list. Without the list, a question about a whole booking stays unknown |
| Which replies the AI sent, and its version | Usually, in the AI platform | Medium | Exposes vendor performance | An AI/human flag and version label per reply; no prompts |
| Which policy each enquiry was assigned to | Only if they ran a split | Medium | Effort | Release dates if there was no split; the result is then descriptive |
| AI bill | Yes | Medium to low | Vendor contract terms | Monthly total for this workflow, or a cost per enquiry |
| Staff minutes per case | Often not: ticket open time is not work time | Low | Staff monitoring | Average handling time from the team lead, or a short timed sample |
| **Individual salaries** | Yes, in HR | **No** | Personal and confidential | **Never request.** Use one average cost per hour, a range labelled as an assumption, or the break-even value |
| Headcount, overtime, outsourcing spend | Yes | Low | Commercially sensitive | Not requested; needed only to prove cash savings |
| Refunds, credits, demurrage charges | Yes, in finance | Low | Commercially sensitive, disputes | Only for incidents the company chooses to include |
| Service rules (ETA tolerance, escalation limits) | Often informal | High | Little | A one-hour interview; we write the rules, they approve them |

## 3. Data levels

| Level | Files | What it supports | Not available |
|---|---|---|---|
| **1 Minimum** | Messages, replies, cases, shipment references, tracking history with recorded time, service rules | Reply correctness, resolution, repeat contacts, response time, critical failures | Money, AI version effects |
| **2 Comparison** | Level 1, AI/human flag, version, assignment or release dates | Differences between versions; causal only with a randomized split | Money |
| **3 Value** | Level 2, AI cost, average handling time, one average hourly cost | Cost per resolution, released capacity, break-even | Cash savings without spending records |

**The first page of a pilot needs only level 1.** `python -m evaluator ... --recommend` then describes today's handling as a whole: solved enquiries, errors, causes and open checks. It does not say what the AI agent alone is worth. In four synthetic companies the true share of solved enquiries was within 1 point of our rate, and in two later ones within 2 points (plan of stage 4, sections 18 and 19).

## 4. What our tests show

`python validation/minimum_data.py` removes files and columns from the 48-enquiry synthetic `tiny` set and verifies it with the local reader (3 enquiries are out of scope in the original).

| Case | Resolved | Failed | Unknown | Out of scope |
|---|---|---|---|---|
| All files | 28 | 2 | 15 | 3 |
| Level 1 files only | 28 | 2 | 15 | 3 |
| Level 1 without tracking | 0 | 0 | 45 | 3 |
| CRM only | 0 | 0 | 45 | 3 |
| Level 1, recorded time not confirmed by the company | 0 | 0 | 45 | 3 |
| Level 1 without our `claimed_*` columns | 28 | 2 | 15 | 3 |
| Level 1 without the reply `purpose` label | 0 | 0 | 45 | 3 |
| Level 1 without the `enquiry_type` label | 0 | 0 | 0 | 48 |

This shows which inputs matter. It says nothing about accuracy on real messages: the 51 replies use only 11 wordings once references and dates are removed.

## 5. Gaps between our data and a real CRM

1. **Labels a CRM will not have.** The evaluator needs `enquiry_type` and the reply `purpose`. We must derive both from the messages (rules first, then the local reader, unclear cases to review) instead of asking the company. *First version built 25 Dec 2026: see `CRM_DATA_MODEL.md`, section 5.*
2. **Messages are too clean.** Add long email threads, quoted history, signatures, typos, missing or several references, attachments mentioned but absent, and real Arabic and French text.
3. **No customer wording in `tiny`.** Its enquiries have a type and a reference but no customer message, although the format supports one.
4. **Partial exports.** Add test sets for each data level and for tracking that keeps only the latest status. *Built 29 Dec 2026: `validation/company_files.py`; results in the [stage 4 plan](plans/2026-12-29_stage4_whole_system.md).*
5. **Setup questions must be explicit.** Intake must ask what the tracking times mean and which files are complete. Without the first answer every result is unknown. *Built 26 Dec 2026 (`evaluator/data_level.py`), together with the question about AI accounts.*

## 6. First questions for a company

**Before the first file**

1. Do you keep past tracking updates with the time each was recorded, or only the latest status? **If only the latest, past replies cannot be verified;** we would have to record tracking from an agreed start date.
2. Can one export link a message to its case and to a booking or container?
3. Can you tell which replies the AI sent?
4. Who can approve sharing 30-50 de-identified enquiries, and what would they need from us?
5. Which of these would you refuse, and why?

**Your rules (one meeting of about half an hour)**

Each answer is one entry of the criteria document. An empty answer decides nothing: the enquiries that depend on it stay unknown. The last column says how many that were in our tests, when only this answer was missing.

| Question | Entry | Became unknown |
|---|---|---|
| Which words in your case records mean "passed on to the team that solves it", "ended, and the request was settled" and "ended without a solution"? A closing code for "no answer from the customer" helps more than "closed" alone | `cases` | **158** |
| How do your messages write 03/04: 3 April or March 4? | `day_first` | **144** |
| The containers of a booking are in different states. Does the newest event give the status of the booking, or the container furthest behind? | `status_if_units_differ` | **76** |
| When a message gives a date without an hour, is it the day at the port or the day in UTC? | `dates_in` | **69** |
| From how many hours on does a wrong arrival time count as a failed reply? | `eta_failed_after_hours` | **49, all of them failures** |
| A customer got a right answer, then the shipment had news, and the customer asks the same again. Does that count as asking again? | `repeat_counts_after_news` | **38, all of them failures** |
| May we read a number with one typing mistake as the only shipment of that customer that fits? Say yes only if the shipment file is complete | `mistyped_numbers` | **27** |
| Does a question about the whole booking, after the same one about its container, count as asking again? | `unit_then_whole_is_repeat` | **18, 16 of them failures** |
| Which other names do your ports have in messages, in every language that you use? | `places`, `also` | not measured |
| The first answer was wrong and a later one was right, or a delay was passed on too late. Is this enquiry solved? | none yet: we count it as solved and show the mistake in its own measure | not measured |

**These answers matter as much as a better model.** Without the seven rules (all but the order of day and month) 445 more of 2,960 enquiries are unknown, and we find 98 of 326 failures instead of 218. A reader that makes no mistakes would settle 320 more than our local AI does.

Measured on four invented companies, read by the local AI, with `validation/company_answers.py`. The order of day and month was measured with a reader without mistakes. A real company will have other shares.

## 7. Sources

Read as search extracts on 24 Dec 2026, not in full; check the original before citing one in the report.

- Companies weigh legal, commercial and reputational risk, with re-identification a central concern: [Future of Privacy Forum, corporate data sharing with researchers](https://fpf.org/wp-content/uploads/2017/11/FPF_Data_Sharing_Report_FINAL.pdf) (general data, not support data specifically).
- Pseudonymized data that can be linked back to a person is still personal data: [EDPB summary of Guidelines 01/2025](https://www.edpb.europa.eu/system/files/2025-02/edpb_summary_202501_pseudonymisation_en.pdf).
- The tracking standard separates when an event was created from when it happened: [DCSA Track and Trace 2.2](https://dcsa.org/wp-content/uploads/2021/10/202110_DCSA_P1_Interface-Standard-for-Track-and-Trace-2.2_Final.pdf). This does not show that a given carrier keeps or exports the history.
- Standard Salesforce field history covers 20 fields per object and is kept 18-24 months: [Field Audit Trail guide](https://developer.salesforce.com/docs/platform/field-history-retention/guide/field-audit-trail.html).
- Ticket time metrics are not work time; agent time needs a separate app: [Zendesk Time Tracking metrics](https://support.zendesk.com/hc/en-us/articles/4408825230490-Time-Tracking-app-Metrics-you-need-to-be-measuring).

Related: [pilot intake plan](../pilot_prospect/INTAKE_AND_VALIDATION.md), [data sources](DATA_SOURCES_AND_ROI.md), [data dictionary](DATA_DICTIONARY.md). Where they ask for more than this profile, this profile takes precedence.
