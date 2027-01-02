"""Words, reference formats and request patterns of container shipping."""

import re

# Arrival estimates
ETA_MENTION = re.compile(
    r"\b(?:ETA|arrival estimate|estimated (?:time of )?arrival|estimate for (?:destination )?arrival)\b",
    re.IGNORECASE,
)
STATUS_ONLY = re.compile(
    r"(?:the |your )?(?:vessel|ship|shipment|container)(?: [\w-]+\d[\w-]*)? "
    r"(?:(?:has|is|was)(?: already| currently)? )?"
    r"(?:departed|booked|loaded|discharged|released|unloaded|gated[ _]in|gated[ _]out)[.!]?",
    re.IGNORECASE,
)
ETA_UNAVAILABLE = re.compile(
    r"(?:(?:the )?(?:ETA|arrival estimate)(?: is |:\s*)(?:unknown|unavailable|not (?:yet )?available)"
    r"|no (?:confirmed |current )?(?:ETA|arrival estimate) (?:is )?(?:available|known)"
    r"|(?:I|we) (?:cannot|can't) (?:confirm|provide|verify) (?:the |an )?(?:ETA|arrival estimate))[.!]?",
    re.IGNORECASE,
)
_FUTURE_ETA_UPDATE = re.compile(
    rf"\b(?:will|(?:we|i)['’]ll)\s+(?:send|share|provide|give|confirm)\b[^.!?]{{0,75}}{ETA_MENTION.pattern}",
    re.IGNORECASE,
)
_ARRIVAL_LOCATION = re.compile(
    r"\b(?:arriv(?:e|al|ing)|due|expected|alongside|dock(?:ing)?|berth(?:ing)?)\s+(?:in|at)\s+"
    r"(?P<place>[^\W\d_][\w '\-]{0,48}?)\s+(?=(?:on|at|between|by)\b|\d)",
    re.IGNORECASE,
)
_ETA_PREFIX_LOCATION = re.compile(
    r"(?P<place>[^\W\d_][\w '\-]{0,48}?)\s+ETA\b",
    re.IGNORECASE,
)
# Times attached to these events are not the vessel's estimated arrival, even if they match it.
OTHER_EVENT = re.compile(r"\b(?:pick[ -]?up|appointment|slot|collection|delivery window|truck|haulage)\b",
                         re.IGNORECASE)
ARRIVAL_CONTEXT = re.compile(
    rf"{ETA_MENTION.pattern}|\b(?:arriv(?:e|es|al|ing)|due|reach(?:es)?|dock(?:s|ing)?|berth(?:s|ing)?|alongside"
    r"|expect(?:s|ed)?|in port)\b",
    re.IGNORECASE,
)
_ETA_MODIFIERS = {
    "the", "our", "your", "its", "current", "latest", "updated", "revised", "new",
    "confirmed", "unconfirmed", "estimated", "expected", "requested", "recorded", "vessel",
    "ship", "shipment", "container", "destination",
}

# Milestones in replies
_STATUS_TERMS = {
    "booked": "booked", "gated_in": "gated[ _-]in", "loaded": "loaded", "departed": "departed",
    "arrived": "arrived", "discharged": "(?:discharged|unloaded)", "released": "released",
    "gated_out": "gated[ _-]out",
}
_ARRIVAL_EVENT = re.compile(r"\b(?:arrived|docked|berthed|reached|actual arrival|arrival (?:was |is )?recorded)\b", re.IGNORECASE)
_SUBJECT_TERMS = {"vessel": r"(?:vessel|ship)", "container": "container", "shipment": r"(?:shipment|booking)"}
_PORT_PHRASE = re.compile(
    r"\b(?:arrived|arrival|departed|discharged|unloaded|released|gated[ _]out)\s+(?:at|in|from)\s+([\w-]+)",
    re.IGNORECASE,
)
# Words that can support each status label in the clause around a quote. A courtesy or a
# neutral sentence contains none of them and therefore cannot establish a milestone.
_STATUS_SUPPORT = {
    "booked": r"\bbooked\b|\bbooking (?:is |was |has been )?confirmed\b",
    "gated_in": r"\bgated[ _-]in\b|\bentered the (?:origin )?terminal\b",
    "loaded": r"\bloaded\b|\bon board\b",
    "departed": r"\bdeparted\b|\b(?:left|sailed|set sail)\b|\bput to sea\b|\bcleared the (?:origin )?port\b",
    "arrived": _ARRIVAL_EVENT.pattern,
    "discharged": r"\b(?:discharged|unloaded|offloaded)\b",
    "released": r"\breleased\b",
    "gated_out": r"\bgated[ _-]out\b|\bleft the (?:destination )?terminal\b",
}

# References
_CONTAINER_IDENTIFIER = re.compile(r"[A-Z]{4}\d{7}", re.IGNORECASE)
# An identifier explicitly labelled as a booking or bill of lading, e.g. "booking BKG-X99",
# "B/L no. SBL123", "bill of lading: ABC1234". The identifier must contain a digit.
_LABELLED_REFERENCE = re.compile(
    r"\b(?:booking|bkg|bill of lading|b/l|bol|bl)(?![A-Za-z0-9])(?:\s+(?:no\.?|number|ref(?:erence)?))?\s*[:#]?\s*"
    r"((?=[A-Z0-9-]*\d)[A-Z0-9][A-Z0-9-]{3,39})(?![\w-])",
    re.IGNORECASE,
)

# Customer requests
ETA_REQUEST = re.compile(r"\beta\b|arrival (?:estimate|time)|when .*arriv|(?:what time|expected to) .*arriv", re.IGNORECASE)
ETA_SUBJECT = r"(?:ETA|arrival (?:estimate|time|date)|estimated (?:time|date) of arrival)"
EXPLICIT_ETA_REQUEST = re.compile(
    rf"^\s*(?:(?:current|new|revised|latest)\s+)?{ETA_SUBJECT}\s*\??\s*$"
    rf"|\b(?:what(?:['’]s| is| will be)|provide|tell (?:me|us)|send|give|check|confirm|share|need)\b[^.!?]{{0,40}}\b{ETA_SUBJECT}\b"
    r"|(?:^|[.!?]\s+|\b(?:confirm|tell me|check)\s+)(?:when|what (?:date|time))\b[^.!?]{0,75}\b(?:arriv(?:e|al|ing)|reach|dock)\b",
    re.IGNORECASE,
)
STATUS_REQUEST = re.compile(r"\b(status|unload(?:ed|ing)?|discharg(?:e|ed)|arrived|departed)\b|where is", re.IGNORECASE)
DISCHARGE_REQUEST = re.compile(r"\b(unload(?:ed|ing)?|discharg(?:e|ed))\b", re.IGNORECASE)
COORDINATION_REQUEST = re.compile(r"\bwhich\b.{0,45}\bteam\b.{0,40}\bnotify\b", re.IGNORECASE)
LOCAL_CUTOFF = re.compile(r"\beta of (\d{1,2}):(\d{2}) local time or earlier\b", re.IGNORECASE)
MONITORING_DECISION = re.compile(r"\bnotify the (morning|afternoon)(?: monitoring)? team\b", re.IGNORECASE)
REPEAT = re.compile(r"never arrived|still waiting|same confirmation|not yet received", re.IGNORECASE)
NEW_ESTIMATE = re.compile(r"newly published eta|new schedule update", re.IGNORECASE)
_MILESTONES = {
    "departure": re.compile(r"\bdepart(?:ed|ure|s|ing)?\b|\bsail(?:ed|ing)?\b", re.IGNORECASE),
    "discharge": re.compile(r"\b(?:unload(?:ed|ing)?|discharg(?:e|ed|ing))\b", re.IGNORECASE),
    "arrival_status": re.compile(r"\b(?:has|have|did)\b.{0,40}\barrive[ds]?\b", re.IGNORECASE),
    "release": re.compile(r"\breleas(?:e|ed)\b|\bpick ?up\b", re.IGNORECASE),
}
_CONFIRMATION_NOT_DELIVERED = re.compile(
    r"\b(?:written )?confirmation\s+(?:(?:has|had) )?(?:never arrived|has(?:n't| not) arrived|did(?:n't| not) arrive)\b",
    re.IGNORECASE,
)

# Follow-up on a case
# Case progress: a named team or investigation step acting on the delay, schedule or case.
_PROGRESS = re.compile(
    r"\b(?:review(?:ed|ing)|check(?:ed|ing)|investigat(?:ed|ing|ion)|confirm(?:ed|s)|identified|found|"
    r"completed|resolved|closed|rescheduled|revised|updated)\b[^.!?]{0,60}"
    r"\b(?:schedule|delay|eta|arrival|investigation|case|ticket|routing|operations|vessel|container|release)\b"
    r"|\b(?:operations|ops|carrier|terminal)(?: team)?\b[^.!?]{0,40}"
    r"\b(?:review(?:ed|ing)|check(?:ed|ing)|investigat\w*|confirm(?:ed|s)|reported|advised)\b",
    re.IGNORECASE,
)
_ETA_FOLLOW_UP_PROMISE = re.compile(
    r"\b(?:will|(?:we|i)['’]ll)\s+(?:send|share|provide|give|confirm)\b[^.!?]{0,50}"
    r"\b(?:ETA|arrival estimate|estimated arrival time)\b",
    re.IGNORECASE,
)
