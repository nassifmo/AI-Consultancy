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

from .case_words import LISTS, key

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Hours = Annotated[float, Field(ge=0, le=24 * 365, allow_inf_nan=False)]
Share = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Weight = Annotated[float, Field(ge=0, le=1000, allow_inf_nan=False)]
MEASURES = ("value", "cost", "staff_time", "risk", "solved")  # what tested options are compared on
UNITS_AND_NUMBERS = ("mistyped_numbers", "status_if_units_differ", "unit_then_whole_is_repeat")
MAX_BYTES = 256 * 1024


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Quiet(_Strict):
    """Leaves later additions out of the record while they are empty, so an approved document keeps its fingerprint."""

    @model_serializer(mode="wrap")
    def _without_empty_additions(self, serialize):
        return {key: entry for key, entry in serialize(self).items() if key not in {"also", "day_first", "dates_in", "eta_failed_after_hours", "repeat_counts_after_news", "cases", *UNITS_AND_NUMBERS} or entry not in (None, [])}


class Limits(_Quiet):
    delay_hours: Hours
    escalation_hours: Hours
    follow_up_hours: Hours
    repeat_window_days: Hours
    repeat_counts_after_news: bool | None = None  # the customer got a right answer, there was news, and asks the same again. Empty: not stated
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


class CaseMeaning(_Strict):
    """The company's own words in its case records. A status, a queue or a closing code can be named."""

    passed_on: Annotated[list[Text], Field(max_length=20)] = []   # passed to the team that solves the case
    solved: Annotated[list[Text], Field(max_length=20)] = []      # closed, and the request was settled
    not_solved: Annotated[list[Text], Field(max_length=20)] = []  # closed without a solution

    @field_validator("*", mode="before")
    @classmethod
    def _empty_means_not_stated(cls, entry):
        return [] if entry is None else entry

    @model_validator(mode="after")
    def _one_meaning_each(self):
        words = [key(word) for name in LISTS for word in dict.fromkeys(getattr(self, name))]
        if twice := sorted({word for word in words if words.count(word) > 1}):
            raise ValueError(f"cases: give each word one meaning only ({', '.join(twice)})")
        return self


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
    mistyped_numbers: bool | None = None  # read a number that is one typing mistake away from exactly one item of the customer as that item. Empty: not stated
    status_if_units_differ: Literal["newest", "slowest"] | None = None  # which one decides: the newest event, or the unit furthest behind. Empty: not stated
    unit_then_whole_is_repeat: bool | None = None  # a question about one unit, then the same one about the whole item. Empty: not stated
    cases: CaseMeaning | None = None  # what the words in the case records mean. Empty: not stated
    critical_failures: list[Text]
    outcome: Literal["verified_resolution", "first_answer_accuracy"] = "verified_resolution"
    service_limits: ServiceLimits = ServiceLimits()
    no_extra_staff_time: bool = False  # for example "no new hires this year"
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] | None = None  # of the cost records
    prices: Annotated[list[Text], Field(max_length=100)] = []  # one sentence per price, in the company's own words
    rates: Annotated[list[Rate], Field(max_length=100)] = []   # the same as a table
    weights: dict[Literal[MEASURES], Weight] = {}  # importance of each measure; only their proportions count
    priorities: Annotated[list[Text], Field(max_length=20)] = []  # in the company's own words, most important first

    @field_validator("cases")
    @classmethod
    def _nothing_named_is_not_stated(cls, entry):
        return entry if entry and any(getattr(entry, name) for name in LISTS) else None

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
        **({} if limits.repeat_counts_after_news is None else {"repeat_counts_after_news": limits.repeat_counts_after_news}),
        "routine_eta_minor_seconds": limits.eta_tolerance_seconds,
        **({} if limits.eta_failed_after_hours is None else {"eta_failed_after_hours": limits.eta_failed_after_hours}),
        "deadline_minor_seconds": limits.deadline_tolerance_seconds,
        "port_timezones": {code: place.timezone for code, place in criteria.places.items()},
        "port_names": {code: place.name for code, place in criteria.places.items()},
        "reference_patterns": list(criteria.reference_formats),
        **({"port_other_names": other} if (other := {code: place.also for code, place in criteria.places.items() if place.also}) else {}),
        **({} if criteria.day_first is None else {"day_first": criteria.day_first}),
        **({} if criteria.dates_in is None else {"dates_in": criteria.dates_in}),
        **{name: stated for name in UNITS_AND_NUMBERS if (stated := getattr(criteria, name)) is not None},
        **({} if criteria.cases is None else {"case_words": criteria.cases.model_dump(mode="json")}),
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
