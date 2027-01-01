"""The company criteria document: what one company wants measured, and under which limits.

One short YAML file per company, reviewed by a person. It replaces the example limits in
``policy.json`` and supplies the operating limits of the decision step. The grading methods stay in
``policy.json``: a company sets limits, not how evidence is checked.

Nothing is filled in for the company. An empty service limit stays unset, and the decision step
then reports that it is not approved. ``evaluator.prices`` turns the price sentences and rates into
prices that Finance approves. ``evaluator.ranking`` uses the weights and the priorities.
"""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_serializer, model_validator
import yaml

from fields import AVAILABLE

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Hours = Annotated[float, Field(ge=0, le=24 * 365, allow_inf_nan=False)]
Share = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Weight = Annotated[float, Field(ge=0, le=1000, allow_inf_nan=False)]
MEASURES = ("value", "cost", "staff_time", "risk", "solved")  # what tested options are compared on
MAX_BYTES = 256 * 1024


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Quiet(_Strict):
    """Leaves later additions out of the record while they are empty, so an approved document keeps its fingerprint."""

    @model_serializer(mode="wrap")
    def _without_empty_additions(self, serialize):
        return {key: entry for key, entry in serialize(self).items() if key not in {"also", "day_first", "dates_in", "eta_failed_after_hours"} or entry not in (None, [])}


class Limits(_Quiet):
    delay_hours: Hours
    escalation_hours: Hours
    follow_up_hours: Hours
    repeat_window_days: Hours
    eta_tolerance_seconds: Hours
    eta_failed_after_hours: Hours | None = None  # an arrival time off by more than this makes the reply a failed one. Empty: not stated
    deadline_tolerance_seconds: Hours

    @model_validator(mode="after")
    def _accepted_is_not_failed(self):
        if self.eta_failed_after_hours is not None and self.eta_failed_after_hours * 3600 < self.eta_tolerance_seconds:
            raise ValueError("eta_failed_after_hours is smaller than the difference that eta_tolerance_seconds accepts")
        return self


class Place(_Quiet):
    name: Text
    timezone: Text
    also: Annotated[list[Text], Field(max_length=20)] = []  # its other names in messages, in every language that is used

    @field_validator("timezone")
    @classmethod
    def _known(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError(f"unknown time zone {value!r}") from error
        return value


class ServiceLimits(_Strict):
    critical_failure_definition: Text | None = None
    max_critical_rate: Share | None = None
    min_service_rate: Share | None = None
    max_degradation: Share | None = None
    approval_ref: Text | None = None


class Rate(_Strict):
    name: Text
    amount: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
    per: Text
    source: Text  # an invoice, contract or approval; never an individual's salary


class CompanyCriteria(_Quiet):
    schema_version: Literal[1]
    company: Text
    field: Literal[AVAILABLE]
    version: Text
    approved_by: Text | None = None
    limits: Limits
    places: dict[Text, Place] = {}
    reference_formats: list[Text] = []
    day_first: bool | None = None  # how messages write 03/04: true for 3 April, false for March 4. Empty: not stated
    dates_in: Literal["local", "UTC"] | None = None  # what a date without an hour means: the time of the place, or UTC. Empty: not stated
    critical_failures: list[Text]
    outcome: Literal["verified_resolution", "first_answer_accuracy"] = "verified_resolution"
    service_limits: ServiceLimits = ServiceLimits()
    no_extra_staff_time: bool = False  # for example "no new hires this year"
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] | None = None  # of the cost records
    prices: Annotated[list[Text], Field(max_length=100)] = []  # one sentence per price, in the company's own words
    rates: Annotated[list[Rate], Field(max_length=100)] = []   # the same as a table
    weights: dict[Literal[MEASURES], Weight] = {}  # importance of each measure; only their proportions count
    priorities: Annotated[list[Text], Field(max_length=20)] = []  # in the company's own words, most important first

    @field_validator("places", "reference_formats", "prices", "rates", "weights", "priorities", mode="before")
    @classmethod
    def empty_means_none_stated(cls, entry, info):
        """``weights:`` with nothing behind it is an empty entry, not a mistake."""
        return ({} if info.field_name in {"places", "weights"} else []) if entry is None else entry


class _UniqueKeys(yaml.SafeLoader):
    """YAML that refuses a repeated entry instead of keeping the last one silently."""


def _mapping(loader, node, deep=False):
    keys = [loader.construct_object(key, deep=deep) for key, _ in node.value]
    repeated = {key for key in keys if keys.count(key) > 1}
    if repeated:
        raise ValueError(f"The criteria document repeats: {', '.join(sorted(map(str, repeated)))}.")
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_UniqueKeys.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def load_criteria(path) -> CompanyCriteria:
    contents = Path(path).read_bytes()
    if len(contents) > MAX_BYTES:
        raise ValueError("The criteria document is too large.")
    try:
        raw = yaml.load(contents.decode("utf-8-sig"), Loader=_UniqueKeys)  # noqa: S506 - a SafeLoader
    except (yaml.YAMLError, UnicodeDecodeError) as error:
        raise ValueError(f"The criteria document is not valid YAML: {error}") from error
    if not isinstance(raw, dict):
        raise ValueError("The criteria document must contain named entries.")
    return CompanyCriteria.model_validate(raw)


def criteria_sha256(criteria: CompanyCriteria) -> str:
    """The fingerprint of the entries. Comments and layout do not change it."""
    return sha256(criteria.model_dump_json().encode("utf-8")).hexdigest()


def policy_for(criteria: CompanyCriteria, base: dict) -> dict:
    """The grading policy with this company's limits and its own list of critical failures."""
    policy = deepcopy(base)
    limits = criteria.limits
    policy["verification"] = {
        "delay_hours": limits.delay_hours,
        "escalation_hours": limits.escalation_hours,
        "followup_hours": limits.follow_up_hours,
        "repeat_window_days": limits.repeat_window_days,
        "routine_eta_minor_seconds": limits.eta_tolerance_seconds,
        **({} if limits.eta_failed_after_hours is None else {"eta_failed_after_hours": limits.eta_failed_after_hours}),
        "deadline_minor_seconds": limits.deadline_tolerance_seconds,
        "port_timezones": {code: place.timezone for code, place in criteria.places.items()},
        "port_names": {code: place.name for code, place in criteria.places.items()},
        "reference_patterns": list(criteria.reference_formats),
        **({"port_other_names": other} if (other := {code: place.also for code, place in criteria.places.items() if place.also}) else {}),
        **({} if criteria.day_first is None else {"day_first": criteria.day_first}),
        **({} if criteria.dates_in is None else {"dates_in": criteria.dates_in}),
    }
    allowed = {name for name, item in policy["criteria"].items() if item["method"] in {"binary", "checklist"}}
    if unknown := set(criteria.critical_failures) - allowed:
        raise ValueError(f"These cannot be critical failures: {', '.join(sorted(unknown))}. "
                         f"Choose from: {', '.join(sorted(allowed))}.")
    for name in allowed:
        item, critical = policy["criteria"][name], name in criteria.critical_failures
        if item["method"] == "checklist":
            item["critical_steps"] = list(item["steps"]) if critical else []
        elif critical:
            item["critical"] = True
        else:
            item.pop("critical", None)
    record = criteria.model_dump(mode="json")
    fingerprint = criteria_sha256(criteria)
    policy["version"] = f"{base['version']}+criteria.{fingerprint[:12]}"
    policy["company_criteria"] = {**record, "sha256": fingerprint}
    return policy


def requirements_for(criteria: CompanyCriteria) -> dict:
    """The operating limits for the decision step. Unset limits stay unset."""
    return {"outcome": criteria.outcome, "service": criteria.service_limits.model_dump(mode="json")}
