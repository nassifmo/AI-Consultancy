"""Shared source-reading rules used by intake, preview, canonical loading and readiness.

One implementation per rule, so the importer, the mapping preview and the evaluator's loader
cannot disagree about what a file contains:

* ``read_csv_records`` reads CSV text within the preparation limits and keeps quoted
  multiline fields intact. Broken quoting or exceeded limits quarantine the whole file,
  because row boundaries can no longer be trusted.
* ``parse_container_refs`` accepts the container-list encodings seen in mapped sources and
  identifies invalid members without discarding the valid ones.
* ``normalize_completeness`` reconciles source-coverage declarations keyed by table name or
  export filename.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from io import StringIO
import json
import re
import threading


MAX_FILE_BYTES = 100 * 1024 * 1024
MAX_TOTAL_BYTES = 300 * 1024 * 1024
MAX_ROWS = 250_000
COMPLETENESS_VALUES = frozenset({"complete", "partial", "unknown"})

# ---------------------------------------------------------------- bounded CSV reading

_FIELD_LIMIT_LOCK = threading.Lock()


def _ensure_field_limit() -> None:
    """Allow any field that fits inside one permitted file.

    ``csv.field_size_limit`` is process-wide. Raising it to the file ceiling and never lowering
    it keeps concurrent readers (for example Streamlit sessions) safe: another reader can only
    become more permissive, never stricter mid-read. Callers still bound total input size.
    """
    with _FIELD_LIMIT_LOCK:
        if csv.field_size_limit() < MAX_FILE_BYTES:
            csv.field_size_limit(MAX_FILE_BYTES)


@dataclass
class CsvRead:
    header: list[str]
    rows: list[dict]
    quarantined: str | None = None  # reason when row boundaries cannot be trusted

    @property
    def ok(self) -> bool:
        return self.quarantined is None


def read_csv_records(text: str, *, max_rows: int = MAX_ROWS, required: tuple[str, ...] = (),
                     delimiter: str = ",") -> CsvRead:
    """Read CSV text into records, preserving quoted multiline values.

    Rows with too many or too few fields stay in ``rows`` (as ``None`` keys or values) so the
    caller can report them individually. Broken quoting, an invalid header or more than
    ``max_rows`` records quarantine the file.
    """
    _ensure_field_limit()
    if len(text.encode("utf-8")) > MAX_FILE_BYTES:
        return CsvRead([], [], "The CSV exceeds the 100 MiB preparation limit.")
    reader = csv.DictReader(StringIO(text, newline=""), strict=True, delimiter=delimiter)
    try:
        header = reader.fieldnames or []
        if not header or not all(header) or len(set(header)) != len(header):
            return CsvRead(list(header), [], "CSV needs unique, nonempty column names.")
        if required and not set(required).issubset(header):
            return CsvRead(list(header), [], f"Expected a CSV header containing {', '.join(required)}.")
        rows = []
        for record in reader:
            if len(rows) == max_rows:
                return CsvRead(list(header), [], f"The CSV exceeds the {max_rows:,} record limit.")
            rows.append(record)
    except csv.Error as error:
        return CsvRead(list(header or []), [], f"Row boundaries are unreliable: {error}")
    return CsvRead(list(header), rows)


# ---------------------------------------------------------------- container identifiers

_CONTAINER_MEMBER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,39}")


@dataclass(frozen=True)
class ContainerRefs:
    """A shipment's container list as received, with valid and invalid members separated."""

    valid: tuple[str, ...] = ()
    invalid: tuple[str, ...] = ()
    original: object = None
    encoding: str = "empty"  # list | json_array_string | semicolon | empty | unreadable

    @property
    def complete(self) -> bool:
        """True when every received member is a usable identifier."""
        return not self.invalid and self.encoding != "unreadable"

    def canonical(self) -> str:
        """Semicolon-separated form for CSV exports (valid members only)."""
        return ";".join(self.valid)


def parse_container_refs(value) -> ContainerRefs:
    """Accept a JSON array, a JSON-array string or a semicolon-separated string."""
    if value is None or value == "":
        return ContainerRefs(original=value)
    members: list
    encoding: str
    if isinstance(value, list):
        members, encoding = value, "list"
    elif isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("["):
            try:
                decoded = json.loads(stripped)
            except (ValueError, RecursionError):
                return ContainerRefs(invalid=(value,), original=value, encoding="unreadable")
            if not isinstance(decoded, list):
                return ContainerRefs(invalid=(value,), original=value, encoding="unreadable")
            members, encoding = decoded, "json_array_string"
        else:
            members, encoding = stripped.split(";"), "semicolon"
    else:
        return ContainerRefs(invalid=(repr(value),), original=value, encoding="unreadable")
    valid, invalid = [], []
    for member in members:
        text = member.strip() if isinstance(member, str) else None
        if text == "" and encoding == "semicolon":
            continue  # "A;B;" or "A;;B": empty separators carry no identifier
        if text and _CONTAINER_MEMBER.fullmatch(text):
            if text.upper() not in {v.upper() for v in valid}:
                valid.append(text)
        else:
            invalid.append(member if isinstance(member, str) else repr(member))
    return ContainerRefs(tuple(valid), tuple(invalid), value, encoding)


# ---------------------------------------------------------------- completeness declarations


@dataclass
class Completeness:
    """Normalized source-coverage declarations, one state per canonical table."""

    states: dict[str, str] = field(default_factory=dict)
    conflicts: dict[str, list] = field(default_factory=dict)
    invalid: dict[str, object] = field(default_factory=dict)
    unrecognized: list[str] = field(default_factory=list)

    def review(self) -> list[dict]:
        items = [{"code": "conflicting_completeness", "table": table, "declared": values}
                 for table, values in sorted(self.conflicts.items())]
        items += [{"code": "invalid_completeness_value", "key": key, "declared": value}
                  for key, value in sorted(self.invalid.items())]
        items += [{"code": "unrecognized_completeness_key", "key": key} for key in self.unrecognized]
        return items


def normalize_completeness(declarations, tables: dict[str, str]) -> Completeness:
    """Map table-name and export-filename keys onto canonical tables.

    ``tables`` maps each canonical table to its export filename. Identical declarations agree;
    conflicting values make that table unknown. Invalid values and unrecognized keys cannot
    establish completeness.
    """
    result = Completeness()
    if not isinstance(declarations, dict):
        if declarations is not None:
            result.invalid["source_completeness"] = declarations
        return result
    by_filename = {filename: table for table, filename in tables.items()}
    seen: dict[str, set] = {}
    for key, value in declarations.items():
        table = key if key in tables else by_filename.get(key)
        if table is None:
            result.unrecognized.append(str(key))
            continue
        if not isinstance(value, str) or value not in COMPLETENESS_VALUES:
            result.invalid[str(key)] = value
            seen.setdefault(table, set()).add("unknown")
            continue
        seen.setdefault(table, set()).add(value)
    for table, values in seen.items():
        if len(values) == 1:
            result.states[table] = next(iter(values))
        else:
            result.states[table] = "unknown"
            result.conflicts[table] = sorted(values)
    result.unrecognized.sort()
    return result
