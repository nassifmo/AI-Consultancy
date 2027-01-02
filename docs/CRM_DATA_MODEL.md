# What a CRM holds about customer support, and the data we can use

Status: research, 24 Dec 2026. Companion to `COMPANY_DATA_PROFILE.md`.
**Read** = we opened the page or the rows. **Extract** = we saw only a search extract; check the original before citing it in the report.

## 1. Why we model Salesforce Service Cloud

- CMA CGM uses Salesforce **Service Cloud** for customer care, with nearly 8,000 agents serving 50,000 customers. Requests for bookings and for changes of cargo, date or delivery port arrive there. (Read: [Salesforce customer story](https://www.salesforce.com/fr/customer-stories/cma-cgm/), undated.)
- Customer care handles **more than 54 million requests a year**. AI-assisted agents manage **tracking requests** and pass complex cases to people. (Read: [CMA CGM](https://www.cmacgm-group.com/en/news-media/ai-now-summit-ai-deployment-across-cma-cgm-group-operations).)
- Customer advisers received about **1 million emails a week**, including requests about vessel routing. (Read: [Reuters via The Star, April 2025](https://www.thestar.com.my/tech/tech-news/2025/04/07/shipping-giant-cma-cgm-and-french-ai-startup-target-customer-service-in-tie-up).)

These sources are public and partly promotional. They do not tell us CMA CGM's own fields, settings or data quality. Zendesk and Dynamics hold equivalent records under other names, so only the mapping changes for another company.

## 2. What the CRM holds

| Record (Salesforce name) | Main fields | Our export | Caution |
|---|---|---|---|
| Customer company and person (`Account`, `Contact`) | ID, name, email, phone, country | `customers` | Names and contacts must be removed before we receive it |
| Case (`Case`) | ID, subject, description, status, priority, origin (email, phone, web), type, reason, owner, created, closed, escalated flag | `enquiries` and `cases` | Type and reason lists are set by each company, are often broad and may be wrong or empty |
| Emails (`EmailMessage`) | Case ID, date, from, to, subject, text, incoming or outgoing | `enquiries` (first incoming), `responses` (outgoing) | Contains quoted history and signatures; long text can be cut |
| Chat transcript (`LiveChatTranscript`) | Case ID, owner, start and end, full text in one field | `enquiries` and `responses` | Must be split into messages; times per line may be missing |
| Internal and public notes (`CaseComment`) | Case ID, text, visible to customer or not, author, date | `responses` only if visible | Internal notes are not replies to the customer |
| Change log (`CaseHistory`) | Case ID, field, old value, new value, who, when | `case_history` | Only for fields the company chose to track, for a limited time |
| Work routing (`AgentWork`) | Case ID, agent, accepted, closed, handle time | `agent_work` | Handle time is how long the item was **open**, not time worked |
| Satisfaction survey | Case ID, score, comment | Not used yet | Few customers answer, and those who do may differ |

**One case can hold several questions, and one question can span several cases.** Our format assumes one enquiry per row, so intake must split and link them.

## 3. What the CRM will not hold

| Missing | Where it is | What we do |
|---|---|---|
| Shipment status and ETA history | Tracking system | Separate export, required |
| Booking or container as a clean field | Often only inside the message; a custom field if we are lucky | Extract it from the text and check it against the shipment list |
| Our `enquiry_type` and reply `purpose` labels | Nowhere | Derive with rules, then the local reader; unclear cases go to review |
| What the reply claimed | Inside the text | Component 2 already extracts it |
| Whether the answer was correct | Nowhere | This is what we measure |
| Which reply the AI wrote, its version, its cost | AI platform or a bot user account | Ask for a flag and a version |
| Salaries | HR | Never requested |

## 4. Public datasets we checked

No public dataset of real container-shipping support messages was found. We found no source that joins support messages with tracking history either, so correctness must still be tested on data we generate.

| Dataset | Real? | What we saw | Licence | Use |
|---|---|---|---|---|
| [Customer Support on Twitter, grouped into conversations](https://huggingface.co/datasets/TNE-AI/customer-support-on-twitter-conversation) | **Real** | 794,335 conversations; **14,843 with UPS**, 81,092 with Amazon | Original listed as CC BY-NC-SA 4.0 (extract); this copy states none | **Best for realistic wording.** Local use only |
| [Help Desk Tickets, Mendeley v3](https://data.mendeley.com/datasets/btm76zndnt) | **Real**, masked | Tickets 2007-2023 with status and owner history, and a sample of messages | CC BY 4.0 | **Best for realistic case histories and timing.** Software support, not shipping |
| [IT Support Tickets](https://huggingface.co/datasets/tasksource/it-support-tickets) | **Real**, masked | 2,229 tickets in several languages, no replies | CC BY 4.0 | Little: IT topics |
| [BPI Challenge 2013](https://data.4tu.nl/datasets/0fc5c579-e544-4fab-9143-fab1f5192432) | **Real** | 7,554 incidents, 65,533 events (extract) | 4TU terms | Backup for case histories |
| [CRMArena-Pro](https://huggingface.co/datasets/Salesforce/CRMArenaPro) | Synthetic | Salesforce's own record layout, 27 objects | CC BY-NC 4.0 | Check our CRM layout against it |
| [Nigeria transport support logs](https://huggingface.co/datasets/electricsheepafrica/nigerian_transport_and_logistics_customer_support_logs) | Looks generated: a ticket marked pending has a resolved time | 120,000 rows, no messages | Other | Do not use |
| Several "customer support tickets" sets, such as [Tobi-Bueck](https://huggingface.co/datasets/Tobi-Bueck/customer-support-tickets) | Synthetic | Generated IT emails | CC BY-NC 4.0 | Do not use |

**What the UPS conversations teach us.** In 14,843 conversations, 10,048 contain the word "tracking" and 10,926 contain "DM". In a sample of 700, half had two messages or fewer, 123 had four or more, and 517 moved the customer to a private message. So real enquiries often lack a reference, the first reply often asks for it, and the answer may be in another channel. Our generator must include all three.

Limits: these are short public posts about parcels, mostly in English. They are not business emails about containers, and they carry no record of the true shipment status.

## 5. How we build the data

1. **Shape:** export files that look like Service Cloud (`Account`, `Contact`, `Case`, `EmailMessage`, `LiveChatTranscript`, `CaseHistory`) plus separate shipment and tracking files. No `enquiry_type`, `purpose` or `claimed_*` columns.
2. **Truth:** keep our generator for shipments, tracking and seeded errors, because only it knows the right answer.
3. **Wording:** write new messages in the style seen in real ones: missing references, typos, anger, several questions in one message, quoted threads, signatures, Arabic and French. Do not copy real posts.
4. **Timing:** take reassignment, reopening and delay patterns from the real help desk history.
5. **Intake:** add a Salesforce mapping profile, message splitting, reference extraction and label derivation.
6. **Check:** compare generated and real text on length, turns and missing references, and have a person try to tell them apart.

**Rules for public data:** keep it on our machines, never commit rows to this public repository, record source and licence, use it for wording and patterns only, and never to claim accuracy on shipping.

**Built so far (25 Dec 2026):**

| Step | Where |
|---|---|
| 1-3 Shape, truth, first wording | `datagen/crm_export.py`, `datagen/phrases/` |
| 5 Conversion, message splitting, reference search, labels | `pilot/salesforce.py`, `pilot/crm_labels.py`, `pilot/topic_reader.py` |
| Whole conversations (`messages.csv`, 26 Dec 2026) | `evaluator/conversations.py`, `pilot/salesforce.py`, `validation/public_conversations.py` |
| Varied replies in the customer's language, and the files of levels 2 and 3 (29 Dec 2026) | `datagen/crm_export.py` (`--replies first --platform`), `datagen/phrases/replies.json` |
| Later messages that ask the same again, ask for something else, or ask nothing (1 Jan 2027) | `build(..., follow_ups="first")` in `datagen/crm_export.py`, `datagen/phrases/followups.json` |
| Numbers with a digit changed, missing, doubled or swapped, in booking and container numbers (2 Jan 2027) | `build(..., untidy_numbers=True)` in `datagen/crm_export.py` |
| Scores | `validation/crm_conversion.py`; the whole system on these files: `validation/company_files.py` |

```
python -m datagen.crm_export --dataset datagen/datasets/tiny --out <folder>
python -m pilot.salesforce --source <folder>/source --out <folder>/exports --reader qwen2.5:7b-instruct
```

**Rules the converter follows**
- A case with an unclear topic, several shipments in one message, or an unreadable message is not judged. It is listed with its reason, and the counts always add up to all customer cases.
- **Phone cases are listed, not judged.** The CRM holds the agent's note of a call, not the words the customer heard. In our synthetic mix half the enquiries are calls, so a company's phone share decides how much of its service we can measure.
- **Who sent a reply** comes from the account type, then from a direct statement in the message, otherwise it is "unknown" (`evaluator/senders.py`). A signature proves nothing. If account and message disagree, the sender is unknown and the quote is kept.
- A reference sent in a later message counts only from the time it was sent.
- A second case about the same shipment within 7 days is linked to the first by account and shipment, as a derived link.
- **A case that is not judged stays in the export** with the type `not_judged` (since 29 Dec 2026; it was left out before). Nobody gives it a verdict, but its working time, its AI use, its share of the monthly fee and the fact that the customer came back still count. Without it, the fee per enquiry was too high and later calls were lost.
- **Files beyond the CRM are optional** and use the case ID: the group of each case, AI runs, working time (`AgentWork`), the bill and Finance's confirmation of it. The company says in `export_notes.json` which are complete. A missing file is never filled.

**Results (synthetic data, 25 Dec 2026)**

The rules were written against our own 44 wordings, so the fair test is the 226 messages that the local model wrote separately (`datagen/phrases/unseen.json`). They were not used to tune the rules.

| Enquiry topic, 226 unseen wordings | Right topic | Right scope only | Sent to review | Wrong scope |
|---|---|---|---|---|
| Fixed rules only | 135 | 19 | 59 | 13 |
| Rules, then local reader | 180 | 23 | 9 | 14 |

- **The scope is right for 90%** with the reader, against 68% with rules alone, and wrong for 6%. On reading the 13 rule errors, about five look like wrong labels from the writer model.
- **Real messages are harder.** On 14,798 real UPS first messages the rules settle only 29%; the rest need the reader or a person. These have no true labels, so they give no accuracy figure. They are public complaints about parcels, not business emails.
- **References and reply purposes** match on every converted case, except 3 of 11 corrections labelled as case updates. Our generator writes these replies, so this shows that the code works, not that it is accurate on real replies.
- **Outcomes on the 48 `tiny` cases** with the real reader: 26 are phone cases, 1 is out of scope and 21 are judged.

| 21 judged cases | Resolved | Unknown | Failed |
|---|---|---|---|
| Our wordings | 13 | 8 | 0 |
| Unseen wordings | 8 | 13 | 0 |

One case marked resolved had truly failed: the customer gave the number of another of their own shipments, and the reply was right for that number. The records cannot show this. Unknown stays high, partly because a request that names a container cannot always be matched to a reply that names the booking (see `plans/2026-12-26_container_matching.md`).

**Not done yet:** step 4 (timing), because the site blocks automatic download of the help desk files; step 6, the comparison judged by a person; cut-off messages; attachments; and a full mapping for a named company.

## 6. Still to confirm with a company

Its own case fields and type lists, whether history tracking was on, how AI replies are marked, how a case links to a booking, and whether chat and phone are recorded in the CRM.

Field sources: Salesforce [Case](https://developer.salesforce.com/docs/platform/object-reference/references/standard-objects/object-case.html), [EmailMessage](https://developer.salesforce.com/docs/platform/field-reference/references/field-reference/salesforce-field-reference-emailmessage.html), [CaseComment](https://developer.salesforce.com/docs/platform/object-reference/references/standard-objects/object-casecomment.html), [CaseHistory](https://developer.salesforce.com/docs/platform/field-reference/references/field-reference/salesforce-field-reference-casehistory2.html), [AgentWork](https://developer.salesforce.com/docs/platform/object-reference/references/standard-objects/object-agentwork.html); [Zendesk tickets](https://developer.zendesk.com/api-reference/ticketing/tickets/tickets/); [Dynamics case](https://learn.microsoft.com/en-us/dynamics365/developer/reference/entities/incident) (all extracts). Chat fields come from the CRMArena-Pro layout (read).
