"""Resolve shipment references and reconstruct the tracking evidence known at a time.

Two gaps in the records are closed only if the company accepts a rule for them (``use_company_rules``):

* **A mistyped number.** It names none of the customer's items, but it is one typing mistake away from exactly one of them.
* **Several units in different states.** The item then has the status of its newest event or of the unit furthest behind.

Without the company's answer both stay unknown. A mistyped number is then only a hint for the person who looks it up.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
import re

from fields import setup_for

from .exports import reference
from .sources import parse_container_refs


_ETA_PRIORITY = {"PLN": 0, "EST": 1, "ACT": 2}
_IDENTIFIER_WORD = re.compile(r"\b[A-Z0-9][A-Z0-9_-]{3,79}\b", re.IGNORECASE)
MIN_MISTYPED = 6  # in a shorter number one changed character says too little


def _key(value):
    return value.strip().upper() if isinstance(value, str) else ""


def _containers(shipment):
    """Valid container members, from any supported encoding (see evaluator.sources)."""
    return parse_container_refs(shipment.get("container_refs")).valid


def container_list_complete(shipment):
    """False when the shipment's container list contains members we could not read."""
    return parse_container_refs(shipment.get("container_refs")).complete


def one_typing_mistake(first, second):
    """Whether one character was changed, left out or added, or two neighbours were swapped."""
    if first == second or abs(len(first) - len(second)) > 1:
        return False
    short, long = sorted((first, second), key=len)
    start = next((place for place, (one, other) in enumerate(zip(short, long)) if one != other), len(short))
    short, long = short[start:], long[start:]
    if len(short) < len(long):
        return short == long[1:]
    return short[1:] == long[1:] or (short[:2] == long[1::-1] and short[2:] == long[2:])


def creation_time_is_visibility(metadata, *, reviewed_synthetic=False):
    """Use creation time only for the benchmark or a reviewed source agreement."""
    proxy = metadata.get("tracking_creation_visibility_ref")
    return reviewed_synthetic or isinstance(proxy, str) and bool(proxy.strip())


@dataclass(frozen=True)
class Target:
    shipment: dict
    container: str | None = None


@dataclass(frozen=True)
class Snapshot:
    status: str | None
    eta: datetime | None
    eta_kind: str | None
    status_refs: list[str]
    eta_refs: list[str]
    units_differ: bool = False  # the item has no single status, because its units are in different states


@dataclass(frozen=True)
class _Event:
    row: dict
    recorded: datetime | None
    available: datetime | None
    occurred: datetime | None
    conflicting: bool

    @property
    def code(self):
        return _key(self.row.get("event_type_code"))

    @property
    def classifier(self):
        return _key(self.row.get("classifier"))

    @property
    def ref(self):
        return reference("tracking_events", self.row)


class Tracking:
    def __init__(self, data):
        self.data = data
        self.setup = setup_for(data)
        self.aliases = defaultdict(list)
        self.conflicting_aliases = defaultdict(set)
        self.events = defaultdict(list)
        self.unscoped_events = "tracking_events" in data.unscoped
        self.creation_is_visibility = creation_time_is_visibility(
            data.metadata, reviewed_synthetic=bool(data.reviewed_synthetic_fixture))
        self.reference_patterns = []
        self.own = defaultdict(set)  # customer -> every reference of their items
        self.read_mistyped, self.differing_units = False, None
        self.given_items = {}  # enquiry ID -> the item that a person found the customer asked about
        self.meant_items = {}  # the same, where the customer's number names another item than the one they meant
        for shipment in data.tables.get("shipments", ()):
            self._index_shipment(shipment)
        for shipment in data.conflicts.get("shipments", ()):
            self._index_shipment(shipment, conflicting=True)
        for row in data.tables.get("tracking_events", ()):
            self._index_event(row)
        for row in data.conflicts.get("tracking_events", ()):
            self._index_event(row, conflicting=True)

    def _index_shipment(self, shipment, conflicting=False):
        booking = _key(shipment.get("booking_ref"))
        aliases = [(booking, None), (_key(shipment.get("bl_ref")), None)]
        aliases.extend((_key(ref), ref) for ref in _containers(shipment))
        for alias, container in aliases:
            if alias:
                self.own[shipment.get("customer_id")].add(alias)
                if conflicting:
                    self.conflicting_aliases[alias].add(shipment.get("customer_id"))
                elif booking:
                    self.aliases[alias].append(Target(shipment, container))

    def _index_event(self, row, conflicting=False):
        booking = _key(row.get("booking_ref"))
        if booking:
            recorded = self.data.time("tracking_events", row.get("event_created_datetime"))
            visibility_value = row.get("event_available_datetime")
            if visibility_value in (None, "") and self.creation_is_visibility:
                available = recorded
            else:
                available = self.data.time("tracking_events", visibility_value)
                if available is not None and recorded is not None and available < recorded:
                    available = None
            self.events[booking].append(_Event(
                row,
                recorded,
                available,
                self.data.time("tracking_events", row.get("event_datetime")),
                conflicting,
            ))
        else:
            self.unscoped_events = True

    def _resolve_exact(self, value, customer_id):
        alias = _key(value)
        conflicting_customers = self.conflicting_aliases.get(alias, ())
        if conflicting_customers and (customer_id is None or customer_id in conflicting_customers):
            return None
        matches = {}
        for target in self.aliases.get(alias, ()):
            if customer_id is None or target.shipment.get("customer_id") == customer_id:
                key = (_key(target.shipment["booking_ref"]), _key(target.container))
                if key in matches and target.shipment != matches[key].shipment:
                    return None
                matches[key] = target
        return next(iter(matches.values())) if len(matches) == 1 else None

    def resolve(self, value, customer_id=None):
        """Match whole aliases, including mutually consistent slash-separated aliases."""
        target = self._resolve_exact(value, customer_id)
        if target is not None or not isinstance(value, str) or "/" not in value:
            return target
        targets = [self._resolve_exact(part, customer_id) for part in value.split("/")]
        if any(target is None for target in targets):
            return None
        bookings = {_key(target.shipment["booking_ref"]) for target in targets}
        containers = {_key(target.container) for target in targets if target.container}
        if len(bookings) != 1 or len(containers) > 1:
            return None
        return next((target for target in targets if target.container), targets[0])

    def references_in_text(self, text):
        """Find shipment references in delivered text.

        Includes indexed aliases, container-shaped IDs, identifiers explicitly labelled as a
        booking or bill of lading, and matches of carrier-configured reference patterns. A
        labelled or patterned identifier that is absent from the data is still returned, so the
        caller treats it as an unknown reference that needs review rather than ignoring it.
        """
        text = text or ""
        found = [
            word for word in _IDENTIFIER_WORD.findall(text)
            if _key(word) in self.aliases or _key(word) in self.conflicting_aliases
            or self.setup.unit_identifier.fullmatch(word)
        ]
        found.extend(match[1] for match in self.setup.labelled_reference.finditer(text))
        for pattern in self.reference_patterns:
            found.extend(match[0] for match in pattern.finditer(text))
        return list(dict.fromkeys(found))

    def set_reference_patterns(self, patterns):
        """Carrier-configured booking or bill-of-lading formats from the versioned policy."""
        self.reference_patterns = [re.compile(rf"(?<![\w-])(?:{pattern})(?![\w-])") for pattern in patterns]

    def use_company_rules(self, settings):
        """The company's answers about mistyped numbers, and about the status of an item whose units differ."""
        self.read_mistyped = settings.get("mistyped_numbers") is True
        self.differing_units = settings.get("status_if_units_differ")

    @staticmethod
    def units(shipment):
        """The parts of an item that have events of their own, such as containers."""
        return _containers(shipment)

    def _through_cutoff(self, as_of):
        if as_of is None or as_of.utcoffset() is None:
            return None
        cutoff = self.data.cutoff
        return min(as_of, cutoff) if cutoff is not None else as_of

    def given_item(self, enquiry, as_of):
        """The item that a person found, unless the records name one themselves."""
        meant = self.meant_items.get(enquiry.get("enquiry_id"))
        given = meant or self.given_items.get(enquiry.get("enquiry_id"))
        if given is None or (meant is None and self.resolve(
                self._recorded_reference(enquiry, as_of), enquiry.get("customer_id")) is not None):
            return None
        at, received = self._through_cutoff(as_of), self.data.time("enquiries", enquiry.get("received_at"))
        return given if at is not None and received is not None and received <= at else None

    def other_items(self, enquiry, reply):
        """The items of the same customer that the reply names in place of the one that the customer's number names."""
        account, named = enquiry.get("customer_id"), [reply.get("shipment_reference"), *self.references_in_text(reply.get("message_text"))]
        asked = self.for_request(enquiry, self.data.cutoff)
        found = [target.shipment["booking_ref"] for value in named if value and (target := self.resolve(value, account)) is not None]
        return [item for item in dict.fromkeys(found) if asked is None or item != asked.shipment["booking_ref"]]

    def near_references(self, value, customer_id):
        """The references of this customer that are one typing mistake away from a number that names none of their items."""
        typed = _key(value)
        if len(typed) < MIN_MISTYPED or self.resolve(value, customer_id) is not None:
            return []
        return sorted(alias for alias in self.own.get(customer_id, ()) if one_typing_mistake(typed, alias)
                      and self._resolve_exact(alias, customer_id) is not None)

    def belongs_to_others(self, value):
        """Whether the records hold this number, but for other customers only."""
        return _key(value) in self.aliases or _key(value) in self.conflicting_aliases

    def read_as(self, enquiry, as_of):
        """The reference that the company's rule reads in place of a mistyped number, or None.

        The number of another customer is a real number, and in an incomplete list of items the right one may be
        missing. Neither is read as a typing mistake.
        """
        if not self.read_mistyped or "shipments" in self.data.unscoped or not self.data.is_complete("shipments"):
            return None
        typed, account = self._recorded_reference(enquiry, as_of), enquiry.get("customer_id")
        near = self.near_references(typed, account)
        if len(near) != 1 or self.belongs_to_others(typed):
            return None
        later = self.resolve(enquiry.get("confirmed_reference"), account)
        return near[0] if later is None or later == self.resolve(near[0], account) else None

    def _request_reference(self, enquiry, as_of):
        return self.given_item(enquiry, as_of) or self.read_as(enquiry, as_of) or self._recorded_reference(enquiry, as_of)

    def _recorded_reference(self, enquiry, as_of):
        as_of = self._through_cutoff(as_of)
        account = enquiry.get("customer_id")
        if as_of is None or not isinstance(account, str) or not account.strip():
            return None
        received = self.data.time("enquiries", enquiry.get("received_at"))
        if received is not None and received > as_of:
            return None
        stated = enquiry.get("stated_reference")
        confirmed = enquiry.get("confirmed_reference")
        if _key(confirmed) and _key(confirmed) != _key(stated):
            confirmed_at = self.data.time("enquiries", enquiry.get("reference_confirmed_at"))
            if confirmed_at is None or (received is not None and confirmed_at < received):
                return None
            if confirmed_at <= as_of:
                stated = confirmed
        return stated

    def for_request(self, enquiry, as_of):
        return self.resolve(self._request_reference(enquiry, as_of), enquiry.get("customer_id"))

    def same_request_target(self, first, later, as_of, *, require_same_container=True):
        """Match authorized shipment scope, with a booking-level option for linked work."""
        if first.get("customer_id") != later.get("customer_id"):
            return False
        account = first.get("customer_id")
        refs = [self._request_reference(row, as_of) for row in (first, later)]
        target, candidate = (self.resolve(ref, account) for ref in refs)
        if target is None or candidate is None:
            for ref, match in zip(refs, (target, candidate)):
                if match is None and (known := self.resolve(ref)) is not None:
                    if known.shipment.get("customer_id") != account:
                        return False
            return None
        if _key(target.shipment["booking_ref"]) != _key(candidate.shipment["booking_ref"]):
            return False
        if _key(target.container) == _key(candidate.container):
            return True
        if target.container and candidate.container:
            return False
        if not require_same_container:
            return True  # The explicit conversation link establishes work at the booking level.
        shipment = target.shipment
        containers = _containers(shipment)
        if len(containers) == 1 and container_list_complete(shipment):
            return _key(containers[0]) == _key(target.container or candidate.container)
        return None

    def whole_and_unit(self, first, later, as_of):
        """Which of two contacts about one item asks about the whole item, "first" or "later", if the other names one unit."""
        if self.same_request_target(first, later, as_of) is not None or not self.same_request_target(
                first, later, as_of, require_same_container=False):
            return None
        return "later" if self.for_request(first, as_of).container else "first"

    def corrected(self, enquiry, as_of):
        """Whether the item of this contact is known only from a person or from the rule on mistyped numbers."""
        return bool(self.given_item(enquiry, as_of) or self.read_as(enquiry, as_of))

    def may_be_mistyped(self, first, later, as_of):
        """Whether the number of one contact names no item of this customer, and is one typing mistake away from the item of the other."""
        for known, typed in ((first, later), (later, first)):
            target, account = self.for_request(known, as_of), typed.get("customer_id")
            if target is None or account != known.get("customer_id"):
                continue
            if any(near.shipment == target.shipment for alias in self.near_references(self._request_reference(typed, as_of), account)
                   if (near := self._resolve_exact(alias, account)) is not None):
                return True
        return False

    def mistyped(self, enquiry, as_of):
        """The number that names none of the customer's items, and the one that it can stand for. None: nothing of that kind."""
        typed = self._recorded_reference(enquiry, as_of)
        near = self.near_references(typed, enquiry.get("customer_id"))
        if not near or self.given_item(enquiry, as_of):
            return None
        return {"given": typed, "near": near, "of_another_customer": self.belongs_to_others(typed), "read_as": self.read_as(enquiry, as_of)}

    def _scoped(self, target, as_of, *, every_unit=False):
        booking = _key(target.shipment["booking_ref"])
        allowed_containers = {_key(target.container)} if target.container else set()
        if every_unit:
            allowed_containers = {_key(unit) for unit in _containers(target.shipment)}
        booking_containers = _containers(target.shipment)
        if not allowed_containers and len(booking_containers) == 1 and container_list_complete(target.shipment):
            allowed_containers.add(_key(booking_containers[0]))
        for event in self._visible(booking, as_of):
            container = _key(event.row.get("container_ref"))
            if not container or container in allowed_containers:
                yield event

    def change_times(self, target, through):
        """Every moment up to ``through`` at which a snapshot of this item can change, and ``through`` itself.

        Events of the other units count too: they can change the status of the whole booking.
        """
        events = self._visible(_key(target.shipment["booking_ref"]), through)
        moments = {moment for event in events for moment in (event.available, event.occurred)
                   if moment is not None and moment <= through}
        return sorted(moments | {through})

    def news_between(self, enquiry, since, until, minor_seconds):
        """Whether the records of this item got anything new: another status or another arrival time. None: not known."""
        target = self.for_request(enquiry, self.data.cutoff or until)
        coverage = self.data.metadata.get("source_completeness")
        if (target is None or self.unscoped_events
                or (coverage is not None and (not isinstance(coverage, dict) or coverage.get("tracking_events") != "complete"))):
            return None
        booking = _key(target.shipment["booking_ref"])
        before, after = ([event.ref for event in self._visible(booking, at)] for at in (since, until))
        if set(before) == set(after):
            return False
        old, new = self.snapshot(target, since), self.snapshot(target, until)
        if None in (old.status, old.eta, new.status, new.eta):
            return None
        return old.status != new.status or abs((new.eta - old.eta).total_seconds()) > minor_seconds

    def _visible(self, booking, as_of):
        """Every event of the booking that the records do not place after ``as_of``."""
        for event in self.events.get(booking, ()):
            if event.available is not None and event.available > as_of:
                continue
            if (event.available is None and event.row.get("event_available_datetime") in (None, "")
                    and event.recorded is not None and event.recorded > as_of):
                continue
            if event.classifier == "ACT" and event.occurred is not None and event.occurred > as_of:
                continue
            yield event

    def snapshot(self, target, as_of, *, status_subject=None, every_unit=False):
        as_of = self._through_cutoff(as_of)
        coverage = self.data.metadata.get("source_completeness")
        incomplete_history = coverage is not None and (
            not isinstance(coverage, dict) or coverage.get("tracking_events") != "complete")
        if target is None or as_of is None or self.unscoped_events or incomplete_history:
            return Snapshot(None, None, None, [], [])
        setup = self.setup
        destination = _key(target.shipment.get("destination"))
        events = list(self._scoped(target, as_of, every_unit=every_unit))
        intermediate_arrival = any(
            event.code == setup.arrival_code
            and _key(event.row.get("location")) not in {"", destination}
            for event in events
        )
        status_events, eta_events = [], []
        uncertain_status, uncertain_eta = [], []
        for event in events:
            kind = setup.by_code.get(event.code)
            if kind is None:
                if not event.code:
                    uncertain_status.append(event)
                    uncertain_eta.append(event)
                continue
            location = _key(event.row.get("location"))
            final_milestone = kind.at_destination
            if final_milestone and destination and location and location != destination:
                continue
            # Legacy exports omit ports where the booking has one identifiable arrival.
            uncertain_scope = final_milestone and (
                not destination or (not location and intermediate_arrival)
            )
            uncertain = (
                uncertain_scope or event.conflicting or event.recorded is None
                or event.available is None or event.occurred is None
                or _key(event.row.get("event_type")) != kind.kind
                or event.classifier not in _ETA_PRIORITY
            )
            subject_matches = (
                status_subject not in setup.subject_kinds
                or (kind.kind == setup.subject_kinds[status_subject]
                    and (status_subject != setup.unit or bool(
                        target.container and _key(event.row.get("container_ref")) == _key(target.container))))
            )
            if subject_matches and event.classifier not in {"EST", "PLN"}:
                (uncertain_status if uncertain else status_events).append(event)
            if event.code == setup.arrival_code:
                (uncertain_eta if uncertain else eta_events).append(event)

        status, status_refs = self._status(status_events, uncertain_status)
        units_differ = False
        if not target.container and not every_unit and setup.unit and status_subject not in setup.subject_kinds:
            status, status_refs, units_differ = self._status_of_all_units(target, as_of, status_subject, status, status_refs)
        eta, eta_kind, eta_refs = self._eta(eta_events, uncertain_eta)
        return Snapshot(status, eta, eta_kind, status_refs, eta_refs, units_differ)

    def happened(self, target, as_of, status):
        """When one status was reached, as far as the records show it at ``as_of``.

        Returns (known, the recorded times, evidence references). ``known`` is False when the log is incomplete or
        unclear, so that a missing time proves nothing. With several units there is one time per unit.
        """
        at, coverage = self._through_cutoff(as_of), self.data.metadata.get("source_completeness")
        if (target is None or at is None or self.unscoped_events or not container_list_complete(target.shipment) or (
                coverage is not None and (not isinstance(coverage, dict) or coverage.get("tracking_events") != "complete"))):
            return False, (), []
        kind = next(event for event in self.setup.events if event.status == status)
        destination, units = _key(target.shipment.get("destination")), {_key(unit) for unit in _containers(target.shipment)}
        wanted = {_key(target.container)} if target.container else units
        times, refs, uncertain = {}, [], False
        for event in self._visible(_key(target.shipment["booking_ref"]), at):
            unit, location = _key(event.row.get("container_ref")), _key(event.row.get("location"))
            if event.code not in {kind.code, ""} or event.classifier in {"EST", "PLN"} or (unit and unit in units - wanted):
                continue
            if kind.at_destination and destination and location and location != destination:
                continue
            refs.append(event.ref)
            if (event.code == "" or (unit and unit not in units) or event.conflicting or event.classifier != "ACT"
                    or None in (event.recorded, event.available, event.occurred) or _key(event.row.get("event_type")) != kind.kind
                    or (kind.at_destination and not destination)):
                uncertain = True
            else:
                times.setdefault(unit, []).append((event.recorded, event.occurred))
        if times and "" not in times and set(times) != wanted:  # some units have reached this status, others have not
            if self.differing_units == "slowest":
                times = {}
            elif self.differing_units is None:
                uncertain = True
        return not uncertain, tuple(sorted({max(found)[1] for found in times.values()})), sorted(set(refs))

    def _status_of_all_units(self, target, as_of, status_subject, status, refs):
        """Use a booking's status only when it holds for every unit in it.

        Some events belong to one unit, so the events of the whole booking can show an older status
        than its units have reached. If the units differ, or the list may miss one, the booking has
        no single verified status and a reply about it is unknown, not wrong. The company can say which
        unit decides when they differ.
        """
        shipment = target.shipment
        listed = {_key(unit) for unit in _containers(shipment)}
        recorded = {_key(event.row.get("container_ref")): event.ref
                    for event in self._visible(_key(shipment["booking_ref"]), as_of)
                    if _key(event.row.get("container_ref"))}
        if not container_list_complete(shipment) or not recorded.keys() <= listed:
            return None, sorted({*refs, *recorded.values()}), False
        if len(listed) < 2 or not recorded:
            return status, refs, False
        each = [self.snapshot(Target(shipment, unit), as_of, status_subject=status_subject) for unit in sorted(listed)]
        found = {item.status for item in each}
        if len(found) > 1 and self.differing_units == "newest":
            newest = self.snapshot(target, as_of, status_subject=status_subject, every_unit=True)
            return newest.status, newest.status_refs, False
        refs = sorted({ref for item in each for ref in item.status_refs})
        if len(found) > 1 and None not in found and self.differing_units == "slowest":
            found = {min(found, key=self.setup.statuses.index)}
        differ = len(found) > 1  # a unit without any event of its own may not have moved yet
        return None if differ else found.pop(), refs, differ

    def _status(self, events, uncertain):
        if uncertain:
            return None, sorted({event.ref for event in uncertain})
        if not events:
            return None, []
        order = self.setup.order
        latest = max((event.occurred, order[event.code]) for event in events)
        selected = [event for event in events if (event.occurred, order[event.code]) == latest]
        return self.setup.by_code[selected[0].code].status, sorted({event.ref for event in selected})

    @staticmethod
    def _eta(events, uncertain):
        if uncertain:
            return None, None, sorted({event.ref for event in uncertain})
        if not events:
            return None, None, []
        latest = max((_ETA_PRIORITY[event.classifier], event.recorded) for event in events)
        selected = [event for event in events if (_ETA_PRIORITY[event.classifier], event.recorded) == latest]
        refs = sorted({event.ref for event in selected})
        times = {event.occurred for event in selected}
        if len(times) != 1:
            return None, None, refs
        return times.pop(), selected[0].classifier, refs

    def _past_arrival(self, target, at):
        """Records that a unit already went through a step after the arrival. They prove an arrival whose own record came late."""
        setup, destination = self.setup, _key(target.shipment.get("destination"))
        later = {event.code for event in setup.events if event.at_destination and setup.unit
                 and event.kind == setup.subject_kinds.get(setup.unit) and setup.order[event.code] > setup.order[setup.arrival_code]}
        return [reference("tracking_events", event.row) for event in self._scoped(target, at, every_unit=not target.container)
                if event.code in later and event.classifier == "ACT" and event.occurred is not None and not event.conflicting
                and destination and _key(event.row.get("location")) == destination]

    def escalation(self, target, received, through, delay_hours):
        through = self._through_cutoff(through)
        if (target is None or received is None or received.utcoffset() is None
                or through is None or through < received):
            return None, None, []
        initial = self.snapshot(target, received)
        if initial.eta_kind == "ACT":
            return False, None, initial.eta_refs
        if proof := self._past_arrival(target, received):
            return False, None, sorted(set(proof))
        plan_ref = reference("shipments", target.shipment)
        plan = self.data.time("shipments", target.shipment.get("planned_arrival"))
        if plan is None:
            return None, None, [plan_ref]
        deadline = plan + timedelta(hours=delay_hours)
        revisions = {
            event.available for event in self._scoped(target, through)
            if event.code == self.setup.arrival_code and event.available is not None and received < event.available <= through
        }
        if through > received:
            # Later unconfirmed revisions may affect whether an escalation became due.
            revisions.add(through)
        unknown = False
        refs = {plan_ref}
        for time in (received, *sorted(revisions)):
            snapshot = initial if time == received else self.snapshot(target, time)
            refs.update(snapshot.eta_refs)
            if snapshot.eta_kind == "ACT" or self._past_arrival(target, time):
                break
            if snapshot.eta is None:
                unknown = True
            elif snapshot.eta > deadline:
                return True, None if unknown else time, sorted(refs)
        return (None if unknown else False), None, sorted(refs)
