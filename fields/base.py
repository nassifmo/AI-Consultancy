"""What a field setup must provide. The core uses these entries and no field-specific words."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from re import Pattern
import re

NEVER = re.compile(r"(?!)")  # matches nothing: the field has no such wording


@dataclass(frozen=True)
class Event:
    """One recorded event type. The order in ``FieldSetup.events`` is the normal order of events."""

    code: str
    status: str
    kind: str
    at_destination: bool = False  # counts only when recorded at the final destination


@dataclass(frozen=True)
class Topic:
    """Something customers write about."""

    description: str  # shown to the AI reader
    words: Pattern    # what the fixed rules look for


@dataclass(frozen=True, kw_only=True)
class FieldSetup:
    name: str
    business: str                 # who answers the customer: "an airline"
    item: str                     # what the customer asks about: shipment, flight
    unit: str | None = None       # a part of the item with its own events: container

    # Records
    events: tuple[Event, ...]
    arrival_code: str             # the event whose time is the arrival estimate or actual arrival
    origin_statuses: frozenset[str] = frozenset()   # statuses that happen at the origin
    subject_terms: Mapping[str, str]                # words that name who or what a status is about
    subject_kinds: Mapping[str, str] = field(default_factory=dict)  # subject -> only this kind of event
    unit_excluded_statuses: frozenset[str] = frozenset()  # statuses the unit's own events cannot show
    unit_identifier: Pattern = NEVER
    labelled_reference: Pattern = NEVER             # group 1 is the reference

    # Words in replies
    status_terms: Mapping[str, str]                 # exact status words
    status_support: Mapping[str, str]               # wording that can support each status
    place_phrase: Pattern = NEVER                   # group 1 is the place
    other_event: Pattern = NEVER                    # events that are not milestones of the item
    progress: Pattern = NEVER                       # wording of real progress on a case

    # Arrival estimates in replies
    eta_mention: Pattern
    status_only: Pattern = NEVER
    eta_unavailable: Pattern = NEVER
    future_eta_update: Pattern = NEVER
    eta_follow_up_promise: Pattern = NEVER
    arrival_context: Pattern
    arrival_location: Pattern = NEVER
    eta_prefix_location: Pattern = NEVER
    eta_modifiers: frozenset[str] = frozenset()

    # Words in customer messages
    eta_request: Pattern
    explicit_eta_request: Pattern
    status_request: Pattern
    unit_request: Pattern = NEVER                   # a question only a unit's own events can answer
    unit_milestones: frozenset[str] = frozenset()   # requested milestones that belong to one unit
    coordination_request: Pattern = NEVER
    local_cutoff: Pattern = NEVER
    monitoring_decision: Pattern = NEVER
    repeat: Pattern = NEVER
    new_estimate: Pattern = NEVER
    milestones: Mapping[str, Pattern] = field(default_factory=dict)
    not_a_milestone: Pattern = NEVER                # removed before a request is read

    topics: Mapping[str, Topic]                     # must include "other"

    # AI reader
    claims_prompt: str
    eta_prompt: str
    prompt_version: str
    # For short questions about one sentence (``evaluator.sentence_reader``). Each status: what a sentence must say, and a
    # note that helps to tell it from its neighbours. Without these entries a field is read as a whole reply only.
    status_meanings: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    place_roles: tuple[str, str] = ("place of departure", "destination")
    one_request: str = ""         # what customers ask in different words but is one request, in one sentence for the AI

    # Optional exact-statement check: (data, tracking, target, question, message, sent, port, port_name)
    # -> None, or (passed, evidence references)
    unit_check: Callable | None = None

    def __post_init__(self):
        codes = [event.code for event in self.events]
        if len(set(codes)) != len(codes) or self.arrival_code not in codes:
            raise ValueError(f"{self.name}: event codes must be unique and include the arrival code.")
        statuses = set(self.statuses)
        for name in ("status_terms", "status_support"):
            if set(getattr(self, name)) != statuses:
                raise ValueError(f"{self.name}: {name} must cover exactly the statuses of its events.")
        if self.status_meanings and tuple(self.status_meanings) != self.statuses:
            raise ValueError(f"{self.name}: status_meanings must cover the statuses of its events, in their order.")
        if not self.origin_statuses | self.unit_excluded_statuses <= statuses:
            raise ValueError(f"{self.name}: a listed status has no event.")
        if "other" not in self.topics:
            raise ValueError(f"{self.name}: the topics need an \"other\".")
        if not set(self.subject_kinds) <= set(self.subject_terms):
            raise ValueError(f"{self.name}: subject_kinds names an unknown subject.")
        if self.unit is not None and self.unit not in self.subject_terms:
            raise ValueError(f"{self.name}: the unit needs subject words.")
        object.__setattr__(self, "by_code", {event.code: event for event in self.events})
        object.__setattr__(self, "order", {code: index for index, code in enumerate(codes)})

    @property
    def statuses(self) -> tuple[str, ...]:
        return tuple(event.status for event in self.events)

    @property
    def subjects(self) -> tuple[str, ...]:
        return (*self.subject_terms, "unspecified")

    @property
    def arrival_status(self) -> str:
        return self.by_code[self.arrival_code].status

    @property
    def wrong_item(self) -> str:
        return f"{self.item} or {self.unit}" if self.unit else self.item
