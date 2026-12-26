"""What customers write about in airline support: a description for the AI reader and words for the fixed rules."""

import re

from fields.base import NEVER, Topic

_I = re.IGNORECASE

TOPICS = {
    "delay": Topic(
        "the flight is late, held, cancelled or missed because of lateness",
        re.compile(r"\bdelay(?:s|ed|ing)?\b|\blate\b|\bcancell?(?:ed|ing|ation)\b|\bstuck\b|\bmissed (?:my|our|the) (?:connect|flight)"
                   r"|\b(?:sitting|waiting) (?:on|at|in) (?:the )?(?:plane|runway|tarmac|gate)\b", _I)),
    "status": Topic(
        "where the flight is, its gate, or when it leaves or arrives, with no complaint about lateness",
        re.compile(r"\bstatus\b|\bon time\b|\bwhat gate\b|\b(?:when|what time)\b.{0,60}\b(?:leav|depart|board|arriv|land|take off)"
                   r"|\bhas\b.{0,40}\b(?:left|departed|landed|arrived)\b", _I)),
    "baggage": Topic(
        "bags that are lost, late or damaged, bag fees or bag rules",
        re.compile(r"\b(?:bags?|baggage|luggage|suitcases?|carry[- ]?ons?)\b", _I)),
    "booking": Topic(
        "a ticket, seat, check-in, change, upgrade, fare, refund, points or account",
        re.compile(r"\b(?:book(?:ed|ing)?|reservations?|tickets?|seats?|check(?:ed|ing)?[ -]?in|upgrades?|fares?|refunds?|vouchers?"
                   r"|points|miles|re-?book(?:ed|ing)?|boarding pass(?:es)?|confirmation (?:code|number)|account|log ?in|password)\b", _I)),
    "other": Topic("anything else, such as staff, food, comfort, wifi or a general opinion", NEVER),
}
