"""Container unloading: exact statements checked against the unloading record of that container."""

import re

from .words import DISCHARGE_REQUEST

_NO_DISCHARGE_RECORDED = re.compile(
    r"(?:As of this message[, ]+)?no (?:unloading|discharge) (?:has been|is|was) recorded"
    r" for (?:your |the )?container (?P<container>[A-Z]{4}\d{7})\.?$", re.IGNORECASE,
)
_DISCHARGE_RECORDED = re.compile(
    r"container (?P<container>[A-Z]{4}\d{7}) (?:was|has been) (?:unloaded|discharged)"
    r" (?:in|at) (?P<port>[^.!?]+?) at (?P<hour>\d{1,2}):(?P<minute>\d{2}) UTC\.?$", re.IGNORECASE,
)
_VESSEL_ARRIVED = re.compile(r"the vessel has arrived (?:in|at) (.+?)\.?$", re.IGNORECASE)
_SIBLING_DISCHARGE = re.compile(
    r"the (?P<hour>\d{1,2}):(?P<minute>\d{2}) unloading was for a different container\.?$", re.IGNORECASE,
)


def _key(value):
    return value.strip().upper() if isinstance(value, str) else ""


def _discharge_events(tracking, target, as_of):
    """Check whether actual destination unloading was recorded for this exact container."""
    as_of = tracking._through_cutoff(as_of)
    if (target is None or not target.container or as_of is None or tracking.unscoped_events
            or not tracking.data.is_complete("tracking_events")):
        return None, None
    destination = _key(target.shipment.get("destination"))
    if not destination:
        return None, None
    present, uncertain = [], []
    for event in tracking._scoped(target, as_of):
        if event.code not in {"DISC", ""} or event.classifier in {"PLN", "EST"}:
            continue
        location = _key(event.row.get("location"))
        if location and location != destination:
            continue
        scoped = _key(event.row.get("container_ref")) == _key(target.container)
        if (event.code == "DISC" and scoped and location == destination and not event.conflicting
                and event.classifier == "ACT" and _key(event.row.get("event_type")) == "EQUIPMENT"
                and all((event.recorded, event.available, event.occurred))):
            present.append(event)
        else:
            uncertain.append(event.ref)
    return present, uncertain


def _discharge_recorded(tracking, target, as_of, *, clock=None):
    """Verify an actual discharge or its UTC clock time using the contemporaneous log."""
    present, uncertain = _discharge_events(tracking, target, as_of)
    if present is None:
        return None, []
    if present:
        refs = sorted({event.ref for event in present})
        if clock is None:
            return True, refs
        if any((event.occurred.hour, event.occurred.minute) == clock for event in present):
            return True, refs
        return (None if uncertain else False), sorted(set(refs + uncertain))
    if uncertain:
        return None, sorted(set(uncertain))
    return False, tracking.snapshot(target, as_of, status_subject="vessel").status_refs


def _sibling_discharge_refs(tracking, target, as_of, hour, minute):
    """Identify a unique matching unloading record for another exact container on this booking."""
    matches = []
    for container in tracking.units(target.shipment):
        if _key(container) == _key(target.container):
            continue
        present, uncertain = _discharge_events(tracking, type(target)(target.shipment, container), as_of)
        if present is None or uncertain:
            return []
        matches.extend(event.ref for event in present if (event.occurred.hour, event.occurred.minute) == (hour, minute))
    return matches if len(matches) == 1 else []


def scoped_discharge_check(data, tracking, target, question, message, sent, port, port_name):
    """Verify explicit supported forms of claims about the requested container's unloading."""
    if not target.container or not DISCHARGE_REQUEST.search(question):
        return None
    ports = {str(item).casefold() for item in (port, port_name) if item}
    if match := _DISCHARGE_RECORDED.fullmatch(message.strip()):
        if match["container"].upper() != target.container.upper() or match["port"].casefold() not in ports:
            return None
        return _discharge_recorded(tracking, target, sent, clock=(int(match["hour"]), int(match["minute"])))
    clauses = [part.strip().rstrip(".") for part in re.split(r"(?<=[.!?])\s+", message) if part.strip()]
    statements = [m for clause in clauses if (m := _NO_DISCHARGE_RECORDED.fullmatch(clause))]
    if len(statements) != 1 or statements[0]["container"].upper() != target.container.upper():
        return None
    recorded, refs = _discharge_recorded(tracking, target, sent)
    if recorded is not False:
        return (False if recorded is True else None), refs
    for clause in clauses:
        if _NO_DISCHARGE_RECORDED.fullmatch(clause):
            continue
        if match := _VESSEL_ARRIVED.fullmatch(clause):
            if match[1].casefold() not in ports:
                return None, refs
            vessel = tracking.snapshot(target, sent, status_subject="vessel")
            refs = [*refs, *vessel.status_refs]
            if vessel.status != "arrived":
                return None, refs
        elif match := _SIBLING_DISCHARGE.fullmatch(clause):
            timezones = data.metadata.get("timezones")
            if not isinstance(timezones, dict) or timezones.get("responses") != "UTC":
                return None, refs
            sibling_refs = _sibling_discharge_refs(tracking, target, sent, int(match["hour"]), int(match["minute"]))
            if not sibling_refs:
                return None, refs
            refs = [*refs, *sibling_refs]
        else:
            return None, refs
    return True, refs
