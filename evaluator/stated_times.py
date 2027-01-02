"""Find every date and clock time in a text, and say what each one means or why that is open.

This module knows calendars and no field: ISO dates, dates with a month name in English, French or
Arabic, and dates in digits. It never guesses. A date without an hour, an hour without a time zone, "around
noon" and 03/04 without the company's day order each keep their own reason, so that a person or a later
rule can settle them.

``WholeDay`` is that later rule for a date without an hour: it stands for the whole day.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

NO_HOUR = "It gives a date without an hour."
NO_DATE = "It gives an hour without a date."
NO_ZONE = "It gives no time zone."
DAY_ORDER = "Day and month could be swapped. The company has not said which comes first."
NOT_A_DATE = "This is not a date in the calendar."
NO_YEAR = "The year is open."
NOT_EXACT = "It gives a range or a rough time."
WRONG_WEEKDAY = "The weekday does not fit the date."
NOT_ONE_MOMENT = "The local clock shows this time twice or never."

# Each month: full names and short forms. Arabic has two sets of names, the second one is used in the Levant.
_MONTHS = (
    "january jan janvier janv يناير كانون_الثاني", "february feb février fevrier févr fevr فبراير شباط", "march mar mars مارس آذار اذار",
    "april apr avril avr أبريل ابريل نيسان", "may mai مايو أيار ايار", "june jun juin يونيو حزيران",
    "july jul juillet juil يوليو تموز", "august aug août aout أغسطس اغسطس آب اب", "september sep sept septembre سبتمبر أيلول ايلول",
    "october oct octobre أكتوبر اكتوبر تشرين_الأول تشرين_الاول", "november nov novembre نوفمبر تشرين_الثاني",
    "december dec décembre decembre déc ديسمبر كانون_الأول كانون_الاول",
)
MONTHS = {name.replace("_", " "): number for number, names in enumerate(_MONTHS, 1) for name in names.split()}
# Monday first, as in ``date.weekday``.
_WEEKDAYS = (
    "monday mon lundi الاثنين الإثنين", "tuesday tue tues mardi الثلاثاء", "wednesday wed mercredi الأربعاء الاربعاء",
    "thursday thu thur thurs jeudi الخميس", "friday fri vendredi الجمعة", "saturday sat samedi السبت", "sunday sun dimanche الأحد الاحد",
)
WEEKDAYS = {name: number for number, names in enumerate(_WEEKDAYS) for name in names.split()}
_DAY_NAME = "|".join(sorted(WEEKDAYS, key=len, reverse=True))
_NAME = "|".join(re.escape(name).replace(r"\ ", r"\s+") for name in sorted(MONTHS, key=len, reverse=True))
_YEAR = r"(?:19|20)\d{2}"
_DATE = re.compile(
    rf"(?<![\w.:/-])(?:(?P<weekday>{_DAY_NAME})\.?,?،?\s+(?:the\s+|le\s+)?)?(?:"
    rf"(?P<y1>{_YEAR})[-/](?P<m1>\d{{2}})[-/](?P<d1>\d{{2}})(?![\d-])"
    rf"|(?P<d2>\d{{1,2}})(?:st|nd|rd|th|er)?\s+(?:of\s+|de\s+)?(?P<n2>{_NAME})(?![^\W\d_])(?:\.(?=,?\s+\d))?(?:,?\s+(?P<y2>{_YEAR})\b)?"
    rf"|(?P<n3>{_NAME})\.?\s+(?P<d3>\d{{1,2}})(?:st|nd|rd|th)?(?![\w:])(?:,?\s+(?P<y3>{_YEAR})\b)?"
    rf"|(?P<a4>\d{{1,2}})(?P<s4>[/.-])(?P<b4>\d{{1,2}})(?P=s4)(?P<y4>{_YEAR}|\d{{2}})(?![\d/-])"
    rf"|(?P<a5>\d{{2}})/(?P<b5>\d{{2}})(?![\d/])"
    rf")", re.IGNORECASE)
_CLOCK = (r"(?:(?P<h>\d{1,2})(?::|\s?h\s?)(?P<mi>\d{2})(?::(?P<se>\d{2}))?(?:\s*(?P<ap>[ap])\.?m\b\.?)?"
          r"|(?P<h2>\d{1,2})\s*(?P<ap2>[ap])\.?m\b\.?|(?P<h3>\d{1,2})\s?h\b)")
_ZONE = (r"(?:\s*,?\s*\(?\s*(?:بتوقيت\s+)?(?:(?P<utc>UTC|GMT|Z)(?P<utc_offset>\s?[+-]\d{1,2}(?::?\d{2})?)?(?![\w:])"
         r"|(?P<offset>[+-]\d{2}:?\d{2})(?![\d:])"
         r"|(?P<local>local\s+time|heure\s+locale|(?:ب)?التوقيت\s+المحلي)(?!\w))\)?)?")
_LINK = r"(?:T|\s*[,،]?\s*(?:(?:at|à|a|الساعة|-|–)\s*)?)"
_AFTER_DATE = re.compile(_LINK + _CLOCK + _ZONE, re.IGNORECASE)
_BEFORE_DATE = re.compile(_CLOCK + _ZONE + r"\s*(?:,|on|le|of|du|في|يوم)?\s*(?:[^\W\d_]+\s+)?$", re.IGNORECASE)
# Words directly before or after a time that turn it into a range or a rough time.
_ROUGH_BEFORE = re.compile(
    r"(?:\b(?:around|about|approx(?:\.|imately)?|by|before|after|until|till|from|since|not|or|between|early|late|mid"
    r"|vers|environ|avant|après|jusqu['’]?(?:au|à)?|dès|depuis|pas|ou|entre|début|fin|mi"
    r"|حوالي|تقريبا|قبل|بعد|حتى|منذ|ليس|أو|بين|أوائل|أواخر|منتصف)"
    r"|\d{1,2}\s*(?:and|to|or|et|au|ou|أو|إلى|و|-|–))[\s-]*(?:the\s+|le\s+|du\s+|l['’])?$", re.IGNORECASE)
_ROUGH_AFTER = re.compile(
    r"\s*[,(]?\s*(?:or\b|ou\b|أو|and\s+\d|et\s+\d|to\s+\d|at\s+the\s+(?:latest|earliest)|au\s+plus\s+t|approx|environ|تقريبا"
    r"|\+\s*/?\s*-|±|[-–]\s*\d)", re.IGNORECASE)
ANYWHERE = (timezone(timedelta(hours=14)), UTC, timezone(timedelta(hours=-12)))  # the first, a middle and the last place to start a day
_DIGITS = {ord(digit): str(index % 10) for index, digit in enumerate("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹")}
_CLOCK_ONLY = re.compile(r"(?<![\w:.+-])" + _CLOCK + _ZONE + r"(?![\w:])", re.IGNORECASE)


@dataclass(frozen=True)
class StatedTime:
    start: int
    end: int
    instant: datetime | None = None  # in UTC
    precision: int | None = None     # the smallest step that the text shows, in seconds
    day: date | None = None          # the calendar day as written
    problem: str | None = None

    def __str__(self):
        return self.instant.isoformat() if self.instant else self.problem

    def after(self, moment):
        """Whether this time lies after ``moment`` in every time zone. A rough or unclear time never surely does."""
        if self.instant is not None:
            return self.instant > moment
        return self.problem == NO_HOUR and all(start > moment for start, _ in WholeDay.of(self.day, ANYWHERE).spans)


@dataclass(frozen=True)
class WholeDay:
    """A date without an hour. It stands for the whole day, in each time zone that the writer can have meant.

    Compared with a recorded moment it is right if that moment lies inside the day. Otherwise the error is
    at least the distance to the near end of the day and at most the distance to its far end.
    """

    day: date
    spans: tuple[tuple[datetime, datetime], ...]  # the start and the end in UTC, for each time zone

    @classmethod
    def of(cls, day, zones):
        """``zones`` are names or time zones. The day starts and ends at their midnight, also when the clocks change."""
        ends = []
        for zone in zones:
            zone = ZoneInfo(zone) if isinstance(zone, str) else zone
            ends.append(tuple(datetime(one.year, one.month, one.day, tzinfo=zone).astimezone(UTC) for one in (day, day + timedelta(days=1))))
        return cls(day, tuple(dict.fromkeys(ends)))

    def isoformat(self):
        return self.day.isoformat()

    def error(self, moment):
        """The smallest and the largest error in seconds, later than ``moment`` as plus."""
        ends = []
        for start, end in self.spans:
            if start <= moment < end:
                ends += [0.0, 0.0]
            else:
                ends += [(start - moment).total_seconds(), (end - moment).total_seconds()]
        return min(ends, key=abs), max(ends, key=abs)

    def fits(self, moment):
        """Whether ``moment`` lies inside the day, or None if it does in one time zone and not in another."""
        inside = {start <= moment < end for start, end in self.spans}
        return inside.pop() if len(inside) == 1 else None

    def within(self, moment, tolerance):
        """Whether the error is at most ``tolerance`` seconds, or None if it depends on the hour or the time zone."""
        near, far = self.error(moment)
        return True if abs(far) <= tolerance else False if abs(near) > tolerance else None

    def before(self, limit):
        """Whether the whole day lies up to ``limit``, or None if the limit falls inside the day."""
        sides = {moment <= limit for start, end in self.spans for moment in (start, end - timedelta(seconds=1))}
        return sides.pop() if len(sides) == 1 else None


def _days(match, sent, day_first):
    """The calendar day that is written, or the reason why it is open."""
    if match["y1"]:
        year, month, day = int(match["y1"]), int(match["m1"]), int(match["d1"])
    elif match["a4"] or match["a5"]:
        first, second, year = int(match["a4"] or match["a5"]), int(match["b4"] or match["b5"]), int(match["y4"] or 0)
        year += 2000 if 0 < year < 100 else 0
        if first <= 12 and second <= 12 and first != second and day_first is None:
            return None, DAY_ORDER
        swapped = first <= 12 and (second > 12 or day_first is False)
        day, month = (second, first) if swapped else (first, second)
    else:
        name = " ".join((match["n2"] or match["n3"]).casefold().split())
        month, day = MONTHS[name], int(match["d2"] or match["d3"])
        year = int(match["y2"] or match["y3"] or 0)
    if not year:  # the year in which this day is nearest to the reply
        near = []
        for candidate in range(sent.year - 1, sent.year + 2):
            try:
                near.append(date(candidate, month, day))
            except ValueError:
                continue
        near = [one for one in near if abs(one - sent.date()) < timedelta(days=183)]
        return (near[0], None) if len(near) == 1 else (None, NO_YEAR if near or (month, day) == (2, 29) else NOT_A_DATE)
    try:
        return date(year, month, day), None
    except ValueError:
        return None, NOT_A_DATE


def _offset(text):
    sign, digits = (-1 if "-" in text else 1), re.sub(r"\D", "", text)
    hours, minutes = (int(digits), 0) if len(digits) <= 2 else (int(digits[:-2]), int(digits[-2:]))
    return timezone(sign * timedelta(hours=hours, minutes=minutes))


def _moment(day, clock, zone_name):
    hour = int(clock["h"] or clock["h2"] or clock["h3"])
    minute, second = int(clock["mi"] or 0), int(clock["se"] or 0)
    if half := (clock["ap"] or clock["ap2"]):
        if not 1 <= hour <= 12:
            return None, NOT_A_DATE
        hour = hour % 12 + (12 if half.casefold() == "p" else 0)
    if clock["utc"]:
        zone = _offset(clock["utc_offset"]) if clock["utc_offset"] else UTC
    elif clock["offset"]:
        zone = _offset(clock["offset"])
    elif clock["local"] and zone_name:
        try:
            zone = ZoneInfo(zone_name)
        except (ZoneInfoNotFoundError, ValueError):
            return None, NO_ZONE
    else:
        return None, NO_ZONE
    try:
        local = datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=zone)
        if local.utcoffset() != local.replace(fold=1).utcoffset():
            return None, NOT_ONE_MOMENT
        return local.astimezone(UTC), None
    except (ValueError, OverflowError):
        return None, NOT_A_DATE


def stated_times(text, sent, zone_name=None, day_first=None):
    """Every date and clock time in ``text``, in order. ``zone_name`` is what "local time" means there."""
    found, taken, text = [], [], text.translate(_DIGITS)
    for match in _DATE.finditer(text):
        clock = _AFTER_DATE.match(text, match.end())
        start, end = match.start(), clock.end() if clock else match.end()
        if clock is None:
            before = _BEFORE_DATE.search(text, taken[-1][1] if taken else 0, match.start())
            if before is not None and (not before.start() or not re.match(r"[\w:.+-]", text[before.start() - 1])):
                clock, start = before, before.start()
        taken.append((start, end))
        day, problem = _days(match, sent, day_first)
        if _ROUGH_BEFORE.search(text[max(0, start - 40):start]) or _ROUGH_AFTER.match(text, end):
            problem = problem or NOT_EXACT
        if day and match["weekday"] and WEEKDAYS[match["weekday"].casefold()] != day.weekday():
            problem = problem or WRONG_WEEKDAY
        if clock is None:
            found.append(StatedTime(start, end, day=day, problem=problem or NO_HOUR))
            continue
        instant = None
        if problem is None:
            instant, problem = _moment(day, clock, zone_name)
        found.append(StatedTime(start, end, instant, None if instant is None else 1 if clock["se"] else 60, day, problem))
    for clock in _CLOCK_ONLY.finditer(text):
        if not any(start < clock.end() and clock.start() < end for start, end in taken):
            found.append(StatedTime(clock.start(), clock.end(), problem=NO_DATE))
    return sorted(found, key=lambda one: one.start)
