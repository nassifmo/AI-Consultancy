"""Words, reference formats and request patterns of airline flight-status support.

A first, small setup. It covers flight status and arrival estimates in English. Departure
estimates ("new departure time 7:45p") are not covered yet.
"""

import re

_I = re.IGNORECASE
_ETA = r"(?:ETA|arrival (?:estimate|time)|estimated (?:time of )?arrival)"

ETA_MENTION = re.compile(rf"\b{_ETA}\b", _I)
STATUS_ONLY = re.compile(
    r"(?:the |your )?(?:flight|plane|aircraft)(?: [\w-]+)? (?:(?:has|is|was)(?: already| currently| been)? )?"
    r"(?:departed|taken off|landed|arrived|cancell?ed|diverted)[.!]?", _I)
ETA_UNAVAILABLE = re.compile(
    rf"(?:no (?:confirmed |current )?{_ETA} (?:is )?(?:available|known)"
    rf"|(?:I|we) (?:cannot|can't|do not|don't) (?:have|confirm|provide) (?:an? |the )?{_ETA}(?: yet)?)[.!]?", _I)
FUTURE_ETA_UPDATE = re.compile(
    rf"\b(?:will|(?:we|i)['’]ll)\s+(?:send|share|provide|give|confirm|update)\b[^.!?]{{0,75}}\b{_ETA}\b", _I)
OTHER_EVENT = re.compile(r"\b(?:boarding|baggage claim|connection|connecting|check[ -]?in)\b", _I)
ARRIVAL_CONTEXT = re.compile(
    rf"\b{_ETA}\b|\b(?:arriv(?:e|es|al|ing)|land(?:s|ing)?|due|expect(?:s|ed)?|touch(?:es|ing)? down)\b", _I)
ARRIVAL_LOCATION = re.compile(
    r"\b(?:arriv(?:e|al|ing)|land(?:ing)?|due|expected)\s+(?:in|at|into)\s+"
    r"(?P<place>[^\W\d_][\w '\-]{0,48}?)\s+(?=(?:on|at|between|by)\b|\d)", _I)

STATUS_TERMS = {
    "departed": "(?:departed|taken off|took off|airborne)", "arrived": "(?:landed|arrived)",
    "diverted": "diverted", "cancelled": "cancell?ed",
}
STATUS_SUPPORT = {
    "departed": r"\b(?:departed|taken off|took off|airborne|in the air|wheels up|left the gate)\b",
    "arrived": r"\b(?:landed|arrived|touched down)\b",
    "diverted": r"\bdiverted\b",
    "cancelled": r"\bcancell?ed\b",
}
SUBJECT_TERMS = {"flight": r"(?:flight|plane|aircraft)"}
PLACE_PHRASE = re.compile(r"\b(?:arrived|landed|departed|took off)\s+(?:at|in|from)\s+([\w-]+)", _I)
LABELLED_REFERENCE = re.compile(
    r"\b(?:flight|flt)\s*(?:no\.?|number|#)?\s*((?:[A-Z]{2}|[A-Z]\d|\d[A-Z])?\d{1,4})\b", _I)

ETA_REQUEST = re.compile(rf"\b{_ETA}\b|\bwhen\b.*\b(?:arriv|land|get in)", _I)
EXPLICIT_ETA_REQUEST = re.compile(
    rf"\b(?:what(?:['’]s| is)|tell me|give|confirm|need)\b[^.!?]{{0,40}}\b{_ETA}\b"
    r"|(?:^|[.!?]\s+)(?:when|what time)\b[^.!?]{0,75}\b(?:arriv(?:e|al|ing)|land|get in)\b", _I)
STATUS_REQUEST = re.compile(
    r"\b(?:status|departed|taken off|left yet|landed|arrived|cancell?ed|diverted|on time|delayed)\b|where is", _I)
REPEAT = re.compile(r"still waiting|still no (?:answer|reply|update)|asked (?:already|before)", _I)
NEW_ESTIMATE = re.compile(r"new (?:schedule|estimate)|rescheduled again", _I)
MILESTONES = {
    "departure": re.compile(r"\b(?:depart(?:ed|ure|s|ing)?|taken off|take off|left yet)\b", _I),
    "arrival_status": re.compile(r"\b(?:has|have|did)\b.{0,40}\b(?:land(?:ed)?|arrive[ds]?)\b", _I),
    "cancellation": re.compile(r"\bcancell?ed\b", _I),
}
PROGRESS = re.compile(
    r"\b(?:checked|confirmed|rebooked|reviewed|resolved|updated)\b[^.!?]{0,60}\b(?:flight|delay|case|ticket|arrival|booking)\b", _I)
