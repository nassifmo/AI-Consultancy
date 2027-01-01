"""Airline support: flight status and delay enquiries.

The flight takes the place of the shipment in the canonical tables: ``shipments.csv`` holds one
flight on one date (``booking_ref`` such as ``AA1587-20171003``, ``bl_ref`` the flight number) and
``tracking_events.json`` its events. A flight has no parts with events of their own.

Leaving the gate and taking off both count as departed, landing and reaching the gate both count as
arrived. Public records give both times, but support messages rarely separate them.
"""

from fields.base import Event, FieldSetup

from . import prompts, words
from .topics import TOPICS

SETUP = FieldSetup(
    name="airline",
    business="an airline",
    item="flight",
    events=(
        Event("DEPA", "departed", "FLIGHT"),
        Event("DIVT", "diverted", "FLIGHT"),
        Event("ARRI", "arrived", "FLIGHT", at_destination=True),
        Event("CANC", "cancelled", "FLIGHT"),
    ),
    arrival_code="ARRI",
    origin_statuses=frozenset({"departed", "cancelled"}),
    subject_terms=words.SUBJECT_TERMS,
    labelled_reference=words.LABELLED_REFERENCE,
    status_terms=words.STATUS_TERMS,
    status_support=words.STATUS_SUPPORT,
    place_phrase=words.PLACE_PHRASE,
    other_event=words.OTHER_EVENT,
    progress=words.PROGRESS,
    eta_mention=words.ETA_MENTION,
    status_only=words.STATUS_ONLY,
    eta_unavailable=words.ETA_UNAVAILABLE,
    future_eta_update=words.FUTURE_ETA_UPDATE,
    eta_follow_up_promise=words.FUTURE_ETA_UPDATE,
    arrival_context=words.ARRIVAL_CONTEXT,
    arrival_location=words.ARRIVAL_LOCATION,
    eta_modifiers=frozenset({"the", "your", "our", "current", "latest", "new", "updated", "flight"}),
    eta_request=words.ETA_REQUEST,
    explicit_eta_request=words.EXPLICIT_ETA_REQUEST,
    status_request=words.STATUS_REQUEST,
    repeat=words.REPEAT,
    new_estimate=words.NEW_ESTIMATE,
    milestones=words.MILESTONES,
    topics=TOPICS,
    claims_prompt=prompts.CLAIMS_PROMPT,
    eta_prompt=prompts.ETA_PROMPT,
    prompt_version=prompts.PROMPT_VERSION,
    one_request="Whether the flight is on time, when it leaves or arrives and why it is late are one and the same request: news about the flight.",
)
