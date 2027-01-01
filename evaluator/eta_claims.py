"""Read explicit ETA claims in the supported customer-facing text formats."""

from datetime import UTC, datetime, timedelta
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .sentence_reader import EXPECTED, HAPPENED, OTHER_TIME
from .stated_times import ANYWHERE, NO_HOUR, WholeDay


DAY_SECONDS = 86400  # how exactly a date without an hour states a time
CLAIM_PREFIX = re.compile(r"\s*(?:(?:is|was|moved to|changed to|of|on)\b\s*)?[:=]?\s*", re.IGNORECASE)
ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?P<seconds>:\d{2})?(?:Z|[+-]\d{2}:\d{2})(?![\w:])")
WRITTEN_TIME = re.compile(
    r"(?P<day>\d{1,2})\s+(?P<month>[A-Za-z]+)\s+(?:(?P<year>\d{4})\s+)?(?:arrival estimate\s+)?(?:at\s+)?"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2})\s+(?P<zone>UTC|local time)\b",
    re.IGNORECASE,
)
DATE_BEFORE = re.compile(r"\b\d{1,2}\s+[A-Za-z]+\s+(?:\d{4}\s+)?$")
CLOCK_TIME = re.compile(r"(?<![\d:])\d{1,2}:\d{2}(?::\d{2})?(?![\d:])")
SENTENCE_TEXT = re.compile(r"[^.!?\n]+")
AMBIGUOUS_TIMING = re.compile(
    r"\b(?:or|between|before|after|until|around|approximately|unless|if|not|"
    r"as early as|as late as|by)\b|\b\d{1,2}\s*[-–—/]\s*\d{1,2}\s+[A-Za-z]",
    re.IGNORECASE,
)
MONTHS = {name: index for index, month in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"), 1
) for name in (month, month[:3])}


def requested_eta_response(message, basis, setup):
    """Distinguish a known omission from wording an assessor still needs to read."""
    if basis in {"sent_message", "ai_quote", "ai_sentence"}:
        return "provided"
    text = (message or "").strip()
    if basis == "no_eta_in_sent_message" and setup.status_only.fullmatch(text):
        return "omitted"
    if setup.eta_unavailable.fullmatch(text):
        return "declared_unavailable"
    return "unknown"


def conflicting_eta_passage(text, port_name, setup):
    """Reject a release-time promise or an explicitly named different arrival location."""
    if not isinstance(text, str) or setup.future_eta_update.search(text):
        return True
    if not port_name:
        return False
    places = [match["place"] for match in setup.arrival_location.finditer(text)]
    places.extend(
        " ".join(word for word in match["place"].split() if word.casefold() not in setup.eta_modifiers)
        for clause in re.split(r"[.!?\n,;:]|\band\b", text, flags=re.IGNORECASE)
        if (match := setup.eta_prefix_location.match(clause.strip()))
    )
    return any(place and not re.search(rf"\b{re.escape(port_name)}\b", place, re.IGNORECASE) for place in places)


def _unambiguous_eta_time(message, timestamp, port_name, setup):
    sentence = next((part[0] for part in SENTENCE_TEXT.finditer(message)
                     if part.start() <= timestamp.start() < timestamp.end() <= part.end()), "")
    # The time must belong to an arrival estimate, not to a pickup or appointment.
    return bool(sentence and not AMBIGUOUS_TIMING.search(sentence) and not conflicting_eta_passage(sentence, port_name, setup)
                and setup.arrival_context.search(sentence) and not setup.other_event.search(sentence))


def _written_instant(match, sent, zone_name):
    month = MONTHS.get(match["month"].casefold())
    if month is None:
        return None
    zone = UTC if match["zone"].casefold() == "utc" else ZoneInfo(zone_name) if zone_name else None
    if zone is None:
        return None
    sent_local = sent.astimezone(zone)
    stated_year = match["year"]
    years = [int(stated_year)] if stated_year else range(sent_local.year - 1, sent_local.year + 2)
    candidates = []
    for year in years:
        try:
            local = datetime(year, month, int(match["day"]), int(match["hour"]), int(match["minute"]), tzinfo=zone)
        except ValueError:
            continue
        if local.utcoffset() != local.replace(fold=1).utcoffset():
            continue  # An ambiguous or skipped local clock time needs a confirmed offset.
        if stated_year or abs(local - sent_local) < timedelta(days=183):
            candidates.append(local.astimezone(UTC))
    return candidates[0] if len(candidates) == 1 else None


def _parse_time(timestamp, *, explicit, sent, message, port_name, port_timezone):
    if explicit:
        value = datetime.fromisoformat(timestamp[0]).astimezone(UTC)
        return value, 1 if timestamp["seconds"] else 60
    # Resolve destination-local wording only if the delivered message names the port.
    zone = (port_timezone if port_name and re.search(r"\b" + re.escape(port_name) + r"\b", message, re.IGNORECASE)
            else None)
    value = _written_instant(timestamp, sent, zone)
    return (value, 60) if value is not None else None


def _in_the_same_passage(quote, observed, message, sent, port_name, port_timezone, times):
    """Whether the quote touches the words that state this time."""
    spans = []
    for pattern in (ISO_TIME, WRITTEN_TIME):
        for match in pattern.finditer(message):
            try:
                parsed = _parse_time(match, explicit=pattern is ISO_TIME, sent=sent, message=message,
                                     port_name=port_name, port_timezone=port_timezone)
            except (ValueError, OverflowError, ZoneInfoNotFoundError):
                continue
            if parsed is not None and parsed[0] == observed:
                spans.append(match.span())
    spans += [(time.start, time.end) for time in times
              if (time.day == observed.day if isinstance(observed, WholeDay) else time.instant == observed)]
    quoted = [match.span() for match in re.finditer(re.escape(quote), message)] if quote else []
    return any(start < stop and begin < end for start, end in spans for begin, stop in quoted)


def eta_disagreement(rules, observed, reading, message, sent, port_name, port_timezone, times=()):
    """How the AI reads the arrival answer differently from the fixed rules, or None.

    Only two opposite readings count. A side that found nothing or is unsure does not disagree.
    """
    if reading is None or reading.state != "classified" or "unknown" in {rules, reading.response}:
        return None
    ai = reading.response
    if rules == ai:
        if ai != "provided" or _in_the_same_passage(reading.reply_quote, observed, message, sent, port_name, port_timezone, times):
            return None
        ai = "another_passage"
    return {"fact": "arrival_estimate", "rules": rules, "rules_value": observed.isoformat() if observed else None,
            "ai": ai, "ai_quote": reading.reply_quote}


def sent_eta(message, sent, port_name, port_timezone, setup):
    """Return the unique, explicit timestamp and how it was obtained."""
    message = message or ""
    mentions = list(setup.eta_mention.finditer(message))
    if not mentions:
        return None, None, "no_eta_in_sent_message"
    values = set()
    for mention in mentions:
        statement = re.split(r"[.!?;\n]", message[:mention.end()])[-1]
        if setup.future_eta_update.search(statement):
            continue
        start = CLAIM_PREFIX.match(message, mention.end()).end()
        explicit = ISO_TIME.match(message, start)
        written = WRITTEN_TIME.match(message, start)
        if not explicit and not written and mention[0].casefold() == "arrival estimate":
            date_before = DATE_BEFORE.search(message, 0, mention.start())
            if date_before:
                written = WRITTEN_TIME.match(message, date_before.start())
        timestamp = explicit or written
        if (timestamp is None or message[timestamp.end():].lstrip()[:1] not in {"", ".", ";", "!", "?"}
                or not _unambiguous_eta_time(message, timestamp, port_name, setup)):
            values.add(None)
            continue
        try:
            values.add(_parse_time(timestamp, explicit=explicit is not None, sent=sent,
                                   message=message, port_name=port_name, port_timezone=port_timezone))
        except (ValueError, OverflowError, ZoneInfoNotFoundError):
            values.add(None)
    if len(values) != 1 or None in values:
        return None, None, "sent_eta_needs_review"
    value, precision = values.pop()
    return value, precision, "sent_message"


def stated_day(day, place, settings):
    """A date without an hour that a message gives for an event at ``place``.

    The company says in its criteria document whether such dates are local or in UTC (``dates_in``). Until then both count.
    """
    local, dates_in = settings["port_timezones"].get(place), settings.get("dates_in")
    if dates_in == "UTC":
        return WholeDay.of(day, ["UTC"])
    if local is None:
        return WholeDay.of(day, ANYWHERE)
    return WholeDay.of(day, [local] if dates_in == "local" else [local, "UTC"])


def arrival_from_sentences(reading, by_rules, port_name, setup, whole_day):
    """The arrival time of a reply that was read sentence by sentence. Returns (value, precision, basis, why it is open).

    Every date and clock time in the reply needs an agreed meaning. A time that no check covers, such as a deadline,
    keeps the reply open, because nobody has checked it. A time that is not about the item is left aside.
    ``whole_day`` turns a date without an hour into its ``WholeDay``.
    """
    observed, precision, basis = by_rules
    arrivals, why = set(), None
    for one in reading.of("time"):
        same = observed is not None and one.time.instant == observed
        if one.value == EXPECTED or (one.value == HAPPENED and one.status == setup.arrival_status):
            if same:
                arrivals.add((observed, precision))
            elif not one.agreed:
                why = why or "The two answers of the AI about a time in the reply differ."
            elif one.time.instant is None and one.time.problem != NO_HOUR:
                why = why or one.time.problem
            elif AMBIGUOUS_TIMING.search(one.sentence) or conflicting_eta_passage(one.sentence, port_name, setup):
                why = why or "The sentence gives the arrival time with a condition or for another place."
            elif one.time.instant is None:
                arrivals.add((whole_day(one.time.day), DAY_SECONDS))
            else:
                arrivals.add((one.time.instant, one.time.precision))
        elif one.agreed and (one.value == OTHER_TIME or one.status):
            if same:
                return None, None, "readers_disagree", "The fixed rules and the AI read this time differently."
        elif not same:
            why = why or "The reply gives a time that is not checked: the AI cannot say what it stands for, or no record covers it."
    moments = [value for value, _ in arrivals if not isinstance(value, WholeDay)]
    if len(moments) == 1:  # "on Monday 16 March. ETA: 16 March 10:00 UTC." gives one time, not two
        arrivals = {(value, size) for value, size in arrivals if value == moments[0] or value.fits(moments[0]) is False}
    if why or len(arrivals) > 1:
        return None, None, "sent_eta_needs_review", why or "The reply gives several arrival times."
    if arrivals:
        return (*arrivals.pop(), "sent_message" if basis == "sent_message" else "ai_sentence", None)
    return observed, precision, basis, None


def quoted_eta(quote, message, sent, port_name, port_timezone, setup):
    """Verify a time supported by the verbatim passage the interpreter selected."""
    unknown = (None, None, "sent_eta_needs_review")
    if not isinstance(quote, str) or not quote.strip() or not isinstance(message, str):
        return unknown
    start = message.find(quote)
    if start < 0 or not isinstance(sent, datetime) or sent.utcoffset() is None:
        return unknown
    matches = [(match, pattern is ISO_TIME) for pattern in (ISO_TIME, WRITTEN_TIME)
               for match in pattern.finditer(message)]
    if len(matches) != 1:
        return unknown
    timestamp, explicit = matches[0]
    if not start <= timestamp.start() < timestamp.end() <= start + len(quote):
        return unknown
    if timestamp.start() and re.match(r"\w", message[timestamp.start() - 1]):
        return unknown
    if any(not timestamp.start() <= clock.start() < clock.end() <= timestamp.end()
           for clock in CLOCK_TIME.finditer(message)):
        return unknown
    if not _unambiguous_eta_time(message, timestamp, port_name, setup):
        return unknown
    suffix = message[timestamp.end():].lstrip()
    if suffix[:1] not in {"", ".", ";", "!", "?", ")", "]"}:
        return unknown
    try:
        parsed = _parse_time(timestamp, explicit=explicit, sent=sent, message=message,
                             port_name=port_name, port_timezone=port_timezone)
    except (ValueError, OverflowError, ZoneInfoNotFoundError):
        return unknown
    return (*parsed, "ai_quote") if parsed is not None else unknown
