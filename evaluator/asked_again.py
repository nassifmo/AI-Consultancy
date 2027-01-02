"""Whether a customer had to ask for the same thing again.

An enquiry counts as solved only if the customer made no repeat contact on the same issue inside the follow-up time
(Fall report, section 3). Three questions decide that for each later contact about the same item:

1. **Does it ask for the same thing?** The word rules and the local AI read both messages. If they contradict each
   other, or nobody can tell, the answer stays open. The same customer and the same item are never enough.
2. **Had the records anything new since the answer?** If not, the answer did not settle the request.
3. If there was news, the customer may only want the latest state. The company says whether that counts
   (``repeat_counts_after_news``). Without its answer the result stays open.

A customer who says that the request is still open, or who asks before a right answer came, always counts.

Before that comes the item. Who asked about the whole item asked about each of its units, so a later question about one
of them is about the same. The other way round the customer may mean the other units, and the company says what counts
(``unit_then_whole_is_repeat``).
"""

from datetime import timedelta

from .replies import new_request, request_intent, same_request_need
from .sentence_reader import asks_again

NOT_SETTLED = "A later contact may ask for the same thing again."
AFTER_NEWS, NEWS_UNKNOWN = "asked_again_after_news", "asked_again_news_unknown"
NOT_READ = "request_intent_unavailable"
WHOLE_ITEM = "asked_about_one_unit_then_the_whole_item"
STILL_OPEN = {"failed", "awaiting_customer", "escalated_open", "closed_unresolved"}
_ANSWERS = {"answer", "correction", "case_update"}


def same_item(verifier, first, later, as_of):
    """Whether a later contact is about the item of the first one: True, False, None, or ``WHOLE_ITEM`` without the company's answer."""
    scope = verifier.tracking.same_request_target(first, later, as_of)
    whole = verifier.tracking.whole_and_unit(first, later, as_of) if scope is None else None
    if whole != "later":
        return True if whole else scope
    stated = verifier.settings.get("unit_then_whole_is_repeat")
    return WHOLE_ITEM if stated is None else stated


def same_request(verifier, first, later):
    """True, False or None: whether the later contact asks for the same thing as the first one."""
    ports = tuple(verifier.settings.get("port_names", {}).values())
    one, two = (request_intent(row, verifier.setup, ports) for row in (first, later))
    by_rules = same_request_need(one, two)
    if one is None or two is None or new_request(one, two):
        return by_rules
    read = asks_again(verifier.claim_reader, first["customer_message"], later["customer_message"], verifier.setup,
                      [row.get(name) for row in (first, later) for name in ("stated_reference", "confirmed_reference")])
    if read is False and later.get("enquiry_type") in {"status", "delay"}:
        return None if by_rules is None else by_rules  # the topic of this contact says that it does ask about the item
    if by_rules is None or read is None:
        return by_rules if read is None else read
    return by_rules if by_rules is read else None


def counts(verifier, first, later, when, before):
    """Whether this later contact shows that the first enquiry was not solved, and why.

    ``before`` is the result of the first enquiry without any later contact: its ``state`` and ``resolved_at``.
    """
    same = same_request(verifier, first, later)
    if same is not True:
        return same, None if same is False else NOT_READ
    if verifier.setup.repeat.search(later.get("customer_message") or ""):
        return True, "explicit_follow_up"
    answers = [sent for row in verifier.responses[first["enquiry_id"]] if row.get("purpose") in _ANSWERS
               and (sent := verifier.data.time("responses", row.get("sent_at"))) is not None and sent < when]
    resolved = verifier.data.time("responses", before["resolved_at"])
    if before["state"] in STILL_OPEN or (resolved is not None and when < resolved) or (not answers and verifier.data.is_complete("responses")):
        return True, "same_request_while_unresolved"
    news = verifier.tracking.news_between(first, max(answers), when, verifier.settings["routine_eta_minor_seconds"]) if answers else None
    if news is False:
        return True, "same_request_nothing_new"
    stated = verifier.settings.get("repeat_counts_after_news")
    return stated if stated is True or news is True else None, AFTER_NEWS if news else NEWS_UNKNOWN


def judge(verifier, first, contacts, received, until, before):
    """The first later contact that counts, or what keeps the question open.

    ``contacts`` holds (row, the answer of ``same_item``) in the order of time. Returns (True, False or None, the
    contacts that matter, the reason).
    """
    data, refs, open_because = verifier.data, [], None
    end = received + timedelta(days=verifier.settings["repeat_window_days"])
    for later, about_it in contacts:
        when = data.time("enquiries", later.get("received_at"))
        if when is None:
            refs, open_because = [*refs, later], open_because or "unknown_timing"
            continue
        if about_it is False or not received < when <= min(end, until):
            continue
        value, reason = counts(verifier, first, later, when, before) if about_it else (None, "ambiguous_contact_link")
        if value is False:
            continue
        if about_it == WHOLE_ITEM:
            value, reason = None, WHOLE_ITEM if value else reason
        refs.append(later)
        if value is True:
            return True, refs, reason
        open_because = open_because or reason
    return (None if refs else False), refs, open_because
