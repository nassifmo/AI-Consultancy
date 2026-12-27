"""Read the amount, unit and currency from one price sentence. Fixed rules only, English and French.

The AI never supplies a number. When the words leave any doubt, the reading holds a question for a
person instead of a value: two amounts, a total for a year, "up to", a condition, another currency, or a
number that nothing explains.
"""

from dataclasses import dataclass, field
from decimal import Decimal
import re

_SPACE = "[ \u00a0\u202f]"
_FIGURE = rf"(?:\d{{1,3}}(?:{_SPACE}\d{{3}})+(?:[.,]\d{{1,2}})?|\d+(?:[.,]\d+)*)"
_WORDS = {
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90,
    "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "sept": 7, "huit": 8, "neuf": 9, "dix": 10, "onze": 11, "douze": 12,
    "quinze": 15, "vingt": 20, "trente": 30, "quarante": 40, "cinquante": 50, "soixante": 60,
}
# Words that make a number something else than the word alone says.
_COMPOUND = ("thirteen|fourteen|sixteen|seventeen|eighteen|nineteen|hundreds?|thousands?|millions?|dozens?|half|quarter|"
             "treize|quatorze|seize|cents?|mille|vingts|douzaine|demie?|quart")
_WORD = "|".join(sorted(_WORDS, key=len, reverse=True))
_NUMBER = rf"(?:{_FIGURE}|\b(?:{_WORD})\b)"
_DOLLAR_COUNTRIES = {"USD", "CAD", "AUD", "NZD", "SGD", "HKD"}
_CODES = "USD|EUR|GBP|CHF|CAD|AUD|NZD|SGD|HKD|AED|SAR|QAR|KWD|EGP|LBP|TRY|MAD|TND|INR|CNY|JPY"
# Codes in capitals only: "try" and "mad" are also words.
_CURRENCY = (rf"(?:US ?\$|[$€£]|\b(?:(?-i:{_CODES})|usd|eur|gbp)\b|\b(?:US |american )?dollars?(?: américains?)?\b|\beuros?\b|\bpounds?\b)")
_MONEY = re.compile(rf"(?P<before>{_CURRENCY})\s?(?P<a>{_NUMBER})|(?P<b>{_NUMBER})\s?(?P<after>{_CURRENCY})", re.I)
_ANY_NUMBER = re.compile(rf"(?<![\w.,]){_FIGURE}(?!\w)|\b(?:{_WORD}|{_COMPOUND})\b|%", re.I)
_BOUND = re.compile(
    r"(?:up to|at most|at least|no more than|not more than|more than|less than|over|under|maximum(?: of)?|minimum(?: of)?|"
    r"between|jusqu['’]à|au plus|au moins|plus de|moins de|maximum(?: de)?|minimum(?: de)?|entre)\s*$", re.I)

_HOURS = rf"{_NUMBER}[\s-]?(?:h|hrs?|hours?|heures?)\b"
_CAP = re.compile(
    rf"(?:up to|at most|no more than|not more than|maximum(?: of)?|capped at|limited to|jusqu['’]à|au plus|au maximum|"
    rf"maximum(?: de)?|plafonnée?s? à|limitée?s? à)\s+(?P<a>{_HOURS})|(?P<b>{_HOURS})\s+(?:at most|maximum|max\b|au plus|au maximum)", re.I)
_TOLERANCE = re.compile(
    rf"(?:more than|over|beyond|above|after|past|exceed(?:s|ing)?|(?:the )?first|plus de|au[- ]delà de|dépass\w*|après|"
    rf"supérieure?s? à|(?:les )?premières)\s+(?:the |a |an |les |une |un )?(?:tolerance of |tolérance de )?(?:first |premières )?"
    rf"(?P<a>{_HOURS})|(?P<b>{_HOURS})\s+(?:tolerance|de tolérance|d['’]écart accept)", re.I)
_PER_HOUR = re.compile(
    r"\b(?:per|an|a|each|every|for each|for every|one|1|une|par|chaque|/)\s*(?:[\w-]+ )?(?:hour|heure|hr|h)\b|/\s*(?:hour|heure|hr|h)\b"
    r"|\bhourly\b|\b(?:de |à )?l['’]heure\b(?! d['’]arrivée)|\bhoraire\b", re.I)
_PER_MINUTE = re.compile(r"\b(?:per|a|each|every|one|1|une|par|chaque)\s+minute\b|/\s*min(?:ute)?\b|\bla minute\b", re.I)
_PERIOD = re.compile(
    r"\b(?:days?|weeks?|months?|years?|annum|quarters?|daily|weekly|monthly|yearly|annual(?:ly)?|jours?|semaines?|mois|"
    r"années?|trimestres?|mensuel\w*|annuel\w*|hebdomadaire\w*)\b|\b(?:par|l['’])\s?an\b|/\s?an\b|\bin total\b|\baltogether\b|\bau total\b",
    re.I)
_ONE = re.compile(
    r"\b(?:per|each|every|whenever|when|if|one|any|chaque|par|quand|lorsqu\w*|si|toute?)\b|^(?:an?|une?)\b|\b(?:for|pour) (?:an?|une?)\b", re.I)
_CANCELLED = re.compile(r"\bno longer\b|\bnot? (?:count|price|charge|value|cost)\w*|\b(?:do|does|did)(?:n['’]t| not) (?:count|price|charge|value|cost)|"
                        r"\bne (?:compt|coût|factur|valoris)\w*\s+(?:plus|pas)\b|\b(?:previously|formerly|used to|autrefois)\b", re.I)
_CONDITION = re.compile(r"\b(?:only|except|unless|provided|excluding|sauf|seulement|uniquement|à condition|hormis)\b", re.I)
_SALARY = re.compile(r"\bsalar(?:y|ies)\b|\bsalaires?\b|\bearns?\b|\bwages?\b|\bis paid\b|\bare paid\b|\bgagne\w*\b|\best payée?\b|\bpaie\b", re.I)
BILL = re.compile(r"\binvoic\w*|\bbills?\b|\bbilled\b|\brefunds?\b|\bcredits?\b|\bcompensat\w*|\bfactur\w*|\bavoirs?\b|\brembours\w*|"
                  r"\bdédommag\w*|\bindemnis\w*", re.I)
_STRAIGHT = str.maketrans({"’": "'", "‘": "'"})


@dataclass
class PriceText:
    """What the words say. ``questions`` maps an open point to the question for a person."""

    amount: Decimal | None = None
    currency: str | None = None
    per: str | None = None
    tolerance_hours: Decimal | None = None
    cap_hours: Decimal | None = None
    questions: dict[str, str] = field(default_factory=dict)


def number(text: str) -> Decimal | None:
    """A written number, or None when it can be read in two ways, such as 1.200."""
    text = text.strip().lower()
    if text in _WORDS:
        return Decimal(_WORDS[text])
    text = re.sub(_SPACE, "", text)
    marks = re.findall(r"[.,]", text)
    if not marks:
        return Decimal(text)
    head, tail = re.split(r"[.,](?=[^.,]*$)", text)
    if len(set(marks)) == 2 and marks[-1] not in marks[:-1]:  # 1,234.50 or 1.234,50
        return Decimal(re.sub(r"[.,]", "", head) + "." + tail)
    if len(set(marks)) == 1 and marks[0] == "," and re.fullmatch(r"\d{1,3}(?:,\d{3})+", text):  # 4,000
        return Decimal(text.replace(",", ""))
    if len(marks) == 1 and len(tail) in (1, 2):  # 7.5 or 7,50
        return Decimal(f"{head}.{tail}")
    return None


def _currency(mark: str, own: str) -> str | None:
    """The currency code. A dollar sign means the company's own dollar."""
    mark = mark.lower()
    if mark.upper() in _CODES.split("|"):
        return mark.upper()
    if mark.startswith(("us", "american")):
        return "USD"
    if "$" in mark or mark.startswith("dollar"):
        return own if own in _DOLLAR_COUNTRIES else "USD"
    if mark == "€" or mark.startswith("euro"):
        return "EUR"
    return own if own in {"GBP", "EGP", "LBP"} and mark.startswith("pound") else "GBP"


def names_money(text: str) -> bool:
    """Whether the sentence speaks of an amount of money, also one that cannot be read."""
    return bool(re.search(_CURRENCY, text, re.I))


def _overlaps(match, spans):
    return any(match.start() < end and start < match.end() for start, end in spans)


def _hours(pattern, text, spans):
    """The number of hours in the only match of ``pattern`` outside ``spans``. Its place is added to ``spans``."""
    found = [match for match in pattern.finditer(text) if not _overlaps(match, spans)]
    if len(found) != 1:
        return None
    match = found[0]
    name = "a" if match["a"] else "b"
    spans.append(match.span(name))
    return number(re.match(_NUMBER, match[name], re.I)[0])


def read_price(text: str, unit: str, own_currency: str) -> PriceText:
    """Read the price of one ``unit``: minute, hour, currency (a bill to use) or something that is counted."""
    text = text.translate(_STRAIGHT)
    reading, ask = PriceText(), {}
    reading.questions = ask
    money = list(_MONEY.finditer(text))
    if _SALARY.search(text):
        ask["salary"] = "This looks like a person's pay. We never use it. What is the average cost of one staff hour?"
    if _CANCELLED.search(text):
        ask["cancelled"] = "The sentence may say that this price no longer counts. Does it count?"
    if _CONDITION.search(text):
        ask["condition"] = "The price seems to hold only in some cases. Which price counts for every case?"
    if unit == "currency":
        if money:
            ask["amount"] = "The amounts come from the bills and finance records, not from this sentence. Use those?"
        return reading

    spans = [match.span() for match in money]
    if len(money) == 1:
        match = money[0]
        reading.amount = number(match["a"] or match["b"])
        reading.currency = _currency(match["before"] or match["after"], own_currency)
        scale = re.match(rf"\s*(?:k|m|{_COMPOUND})\b", text[match.end():], re.I) if match["before"] else None
        compound = re.search(rf"(?:{_WORD}|{_COMPOUND})[\s-]+(?:and |et )?$", text[:match.start()], re.I)
        if reading.amount is None or scale or compound:
            reading.amount = None
            ask["amount"] = f"How much is \"{match[0].strip()}\" in figures?"
        elif _BOUND.search(text[:match.start()]):
            ask["amount"] = "The sentence gives a limit, not one price. Which amount counts for one?"
        if reading.currency != own_currency:
            ask["currency"] = f"The price is in {reading.currency}, the cost records are in {own_currency}. What is it in {own_currency}?"
    else:
        ask["amount"] = "Which amount counts for one?" if money else "The sentence gives no amount. What does one cost?"

    if unit == "hour":
        reading.cap_hours = _hours(_CAP, text, spans)
        reading.tolerance_hours = _hours(_TOLERANCE, text, spans)
        if reading.tolerance_hours is None:
            ask["tolerance"] = "How many hours of error are accepted before the price counts? Use 0 for none."
    hour, minute = _PER_HOUR.search(text), _PER_MINUTE.search(text)
    if _PERIOD.search(text):
        ask["unit"] = "The sentence names a day or a longer period. What does one unit cost?"
    elif unit in {"minute", "hour"}:
        reading.per = "hour" if hour and not minute else "minute" if minute and not hour and unit == "minute" else None
        if reading.per is None:
            ask["unit"] = "Is the price for one hour?" if unit == "hour" else "Is the price for one hour or for one minute of staff work?"
    elif hour or minute:
        ask["unit"] = f"The sentence prices time, but this line counts one {unit}. What does one {unit} cost?"
    elif not _ONE.search(text):
        ask["unit"] = f"Is the amount for one {unit}?"
    else:
        reading.per = unit

    counted_one = [match.span() for match in _PER_HOUR.finditer(text)] + [match.span() for match in _PER_MINUTE.finditer(text)]
    rest = [match[0] for match in _ANY_NUMBER.finditer(text) if not _overlaps(match, spans + counted_one)]
    if rest:
        ask["number"] = f"The sentence also says \"{rest[0]}\". Does it change the price?"
    return reading
