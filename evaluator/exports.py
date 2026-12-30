"""Load the shipment records the evaluator is permitted to inspect."""

import csv
from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
import json
from math import isfinite
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .senders import apply_accounts
from .sources import MAX_FILE_BYTES, MAX_ROWS, Completeness, normalize_completeness, read_csv_records
from .synthetic_provenance import identify_exports


# The first column is the stable record ID used for deduplication.
TABLES = {
    "customers": ("customers.csv", ("customer_id",)),
    "shipments": ("shipments.csv", ("booking_ref", "customer_id")),
    "tracking_events": (
        "tracking_events.json",
        ("event_id", "booking_ref", "event_type", "event_type_code", "classifier", "event_created_datetime", "event_datetime"),
    ),
    "enquiries": ("enquiries.csv", ("enquiry_id", "customer_id", "received_at", "enquiry_type")),
    "agent_runs": ("agent_runs.json", ("run_id", "enquiry_id", "started_at", "ended_at", "steps")),
    "responses": ("responses.csv", ("response_id", "enquiry_id", "sent_at", "actor_type", "purpose")),
    "cases": ("cases.csv", ("case_id", "enquiry_id", "opened_at")),
    "case_history": ("case_history.csv", ("history_id", "case_id", "changed_at", "field")),
    "agent_work": ("agent_work.csv", ("work_id", "accepted_at", "agent_id")),
}
ANALYSIS_TABLES = {
    "ai_invoice": ("ai_invoice.csv", ("period", "line_item", "quantity", "unit_price", "amount", "currency")),
    "ai_invoice_reconciliation": (
        "ai_invoice_reconciliation.csv",
        ("period", "line_item", "currency", "expected_amount", "approved_by", "source_ref"),
    ),
    "rollout_log": ("rollout_log.csv", ("date", "agent_version", "arm_assignment_rule")),
    "staffing": ("staffing.csv", ("month", "support_headcount")),
    "company_qa": ("company_qa.csv", ("review_id", "response_id", "enquiry_id", "criterion_key",
                                      "rubric_version", "label")),
    # Independent allocator events for a declared experiment (see evaluator/attribution.py).
    "allocations": ("allocations.csv", ("allocation_id", "experiment_id", "block_id", "enquiry_id",
                                        "assigned_policy", "assigned_at", "source_ref")),
}
# Every message of each conversation. Used only when it is supplied; older exports are unchanged by it.
CONVERSATION_TABLES = {
    "messages": ("messages.csv", ("message_id", "conversation_id", "sent_at", "sender_side")),
}
ALL_TABLES = TABLES | ANALYSIS_TABLES | CONVERSATION_TABLES
# The enquiry type of a contact that happened but whose words are not in the records, such as a phone call.
# It is never judged. Its staff time, its AI use and the fact that the customer came back still count.
NOT_JUDGED = "not_judged"
ANALYSIS_KEYS = {"ai_invoice": ("period", "line_item", "currency"),
                 "ai_invoice_reconciliation": ("period", "line_item", "currency"),
                 "rollout_log": ("date", "agent_version", "region")}
# Optional inputs: their absence is normal and is not an input issue.
OPTIONAL_TABLES = frozenset({"ai_invoice_reconciliation", "company_qa", "allocations", "experiment_manifest"})
# Company invoices identify each billed line; monthly aggregates use ANALYSIS_KEYS.
INVOICE_LINE_KEYS = ("billing_account_id", "invoice_id", "invoice_line_id")
TARIFF_IDENTITY_KEYS = ("provider", "account_id", "billed_model")


def record_identity(table: str, row: dict) -> str | None:
    """The stable identity used for deduplication and conflict detection, shared with intake."""
    if table == "ai_invoice" and any(row.get(key) not in (None, "") for key in INVOICE_LINE_KEYS):
        if all(isinstance(row.get(key), str) and row[key].strip() for key in INVOICE_LINE_KEYS):
            return "line:" + "|".join(row[key].strip() for key in INVOICE_LINE_KEYS)
        return None  # A partial line identity cannot be deduplicated safely.
    if table in ANALYSIS_KEYS:
        identity = "|".join(str(row.get(column) or "") for column in ANALYSIS_KEYS[table])
        tariff = [str(row.get(column) or "") for column in TARIFF_IDENTITY_KEYS]
        # Aggregates billed under separate tariffs (provider, account, billed model) are distinct records.
        return identity + "|" + "|".join(tariff) if table == "ai_invoice" and any(tariff) else identity
    record_id = row.get(ALL_TABLES[table][1][0])
    return record_id if isinstance(record_id, str) and record_id.strip() else None
EXPORT_FILENAMES = frozenset(filename for filename, _ in ALL_TABLES.values()) | {
    "export_metadata.json", "cost_parameters.json", "experiment_manifest.json"
}
MEASURED_WORK_METHODS = frozenset({"logged", "timed"})


@dataclass
class ExportData:
    tables: dict[str, list[dict]] = field(default_factory=dict)
    available: set[str] = field(default_factory=set)
    metadata: dict = field(default_factory=dict)
    issues: list[dict] = field(default_factory=list)
    conflicts: dict[str, list[dict]] = field(default_factory=dict)
    unscoped: set[str] = field(default_factory=set)
    cutoff: datetime | None = None
    cost_parameters: dict | None = None
    experiment_manifest: dict | None = None  # optional, versioned experiment design
    files: dict = field(default_factory=dict)
    input_rows: dict[str, list] = field(default_factory=dict, repr=False)
    row_issues: dict[str, list[dict]] = field(default_factory=dict, repr=False)
    intake_approval: dict | None = None
    completeness: Completeness | None = None  # normalized once by the loader
    intake_lineage: str | None = None  # prepared_source, normalized_extract or legacy_unverified
    reviewed_synthetic_fixture: str | None = None

    def is_complete(self, table: str) -> bool:
        """Check an explicit source-owner declaration when one accompanies the export.

        Historical synthetic benchmarks predate completeness declarations.
        Other exports require explicitly confirmed coverage. Declarations are normalized by
        the loader: table-name and export-filename keys agree, conflicts and invalid values
        are unknown.
        """
        if "source_completeness" not in self.metadata:
            return table in self.available
        states = self.completeness.states if self.completeness is not None else (
            normalize_completeness(self.metadata.get("source_completeness"), _FILENAMES).states)
        return states.get(table) == "complete" and table in self.available

    def completeness_state(self, table: str) -> str:
        """complete, partial, unknown, or unspecified when no declaration covers the table."""
        if "source_completeness" not in self.metadata:
            return "unspecified"
        states = self.completeness.states if self.completeness is not None else {}
        return states.get(table, "unspecified")

    def time(self, table: str, value: object) -> datetime | None:
        """Return a UTC instant when the export provides an unambiguous time."""
        if not isinstance(value, str):
            return None
        value = value.strip()
        if "T" not in value and " " not in value:
            return None  # A date or a blank cannot establish an instant.
        try:
            timestamp = datetime.fromisoformat(value)
            if timestamp.utcoffset() is None:
                timezones = self.metadata.get("timezones")
                name = timezones.get(table) if isinstance(timezones, dict) else None
                if not isinstance(name, str):
                    return None
                zone = UTC if name == "UTC" else ZoneInfo(name)
                local = timestamp.replace(tzinfo=zone, fold=0)
                if local.utcoffset() != local.replace(fold=1).utcoffset():
                    return None  # Ambiguous or skipped local clock time.
                timestamp = local
            return timestamp.astimezone(UTC)
        except (ValueError, OverflowError, ZoneInfoNotFoundError):
            return None


_FILENAMES = {table: filename for table, (filename, _) in ALL_TABLES.items()}


def reference(table: str, row: dict) -> str:
    filename, columns = ALL_TABLES[table]
    return f"{filename}#{row[columns[0]]}"


def _object(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key!r}.")
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON value {value!r}.")


def finite_json_float(value: str) -> float:
    number = float(value)
    if not isfinite(number):
        raise ValueError("JSON contains a number outside the supported range.")
    return number


def _read_json(source: str):
    return json.loads(source, object_pairs_hook=_object, parse_constant=_invalid_constant,
                      parse_float=finite_json_float)


def _read_metadata(source: str) -> dict:
    metadata = _read_json(source)
    if not isinstance(metadata, dict):
        raise ValueError("Expected a JSON object for export metadata.")
    return metadata


def _read_rows(source: str, filename: str, columns: tuple[str, ...]) -> list:
    if filename.endswith(".json"):
        rows = _read_json(source)
        if not isinstance(rows, list):
            raise ValueError("Expected a JSON array of records.")
        return rows
    read = read_csv_records(source, max_rows=MAX_ROWS, required=columns)
    if not read.ok:
        raise ValueError(read.quarantined)
    return read.rows


def _load_file(root: Path, filename: str, table: str, data: ExportData, reader):
    path = root / filename
    if table in OPTIONAL_TABLES and not path.exists() and not path.is_symlink():
        data.files[filename] = {"name": filename, "sha256": None, "row_count": None, "status": "not_supplied"}
        return None
    info = data.files.setdefault(filename, {"name": filename, "sha256": None, "row_count": None, "status": "missing"})
    try:
        if path.is_symlink():
            raise ValueError("Symbolic links are not accepted for export files.")
        resolved = path.resolve(strict=True)
        if resolved.parent != root or resolved.name != filename or not resolved.is_file():
            raise ValueError("Expected a regular file inside the exports directory.")
        if filename.endswith(".csv") and resolved.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("The CSV exceeds the 100 MiB preparation limit.")
        contents = resolved.read_bytes()
        info["sha256"] = hashlib.sha256(contents).hexdigest()
        parsed = reader(contents.decode("utf-8-sig"))
        info.update(status="loaded", row_count=len(parsed) if isinstance(parsed, list) else 1)
        return parsed
    except FileNotFoundError:
        data.issues.append({"table": table, "code": "missing_file", "detail": filename})
    except (OSError, ValueError, csv.Error, RuntimeError) as error:
        info["status"] = "invalid"
        data.issues.append({"table": table, "code": "invalid_file", "detail": str(error)})
    data.unscoped.add(table)
    return None


def _read_table(data: ExportData, table: str, rows: list, columns: tuple[str, ...]) -> None:
    id_key = columns[0]
    unique = {}
    conflicting = {}
    malformed = set()
    seen = {}
    is_csv = ALL_TABLES[table][0].endswith(".csv")
    issues_before = len(data.issues)
    data.input_rows[table] = rows
    row_issues = data.row_issues.setdefault(table, [])

    def issue(code, index, record_id=None, fields=()):
        row_issues.append({"kind": code, "row_number": index, "record_id": record_id, "fields": list(fields)})

    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            issue("malformed_row", index)
            data.issues.append({"table": table, "code": "malformed_row", "row": index})
            data.unscoped.add(table)
            continue
        record_id = record_identity(table, row)
        if record_id is None:
            fields = INVOICE_LINE_KEYS if table == "ai_invoice" and row.get(id_key) else (id_key,)
            issue("missing_record_id", index, fields=fields)
            data.issues.append({"table": table, "code": "missing_record_id", "row": index})
            data.unscoped.add(table)
            continue
        copies = seen.setdefault(record_id, [])
        if any(row == prior for prior in copies):
            issue("exact_duplicate", index, record_id)
        else:
            copies.append(row)
        if (
            None in row
            or (is_csv and None in row.values())
            or not set(columns).issubset(row)
            or any(value is not None and not isinstance(value, str) for key, value in row.items()
                   if key in columns and key != "steps")
        ):
            issue("malformed_row", index, record_id)
            malformed.add(record_id)
            data.issues.append({"table": table, "code": "malformed_row", "record_id": record_id})
        elif any(row[column] is None or row[column] == "" for column in columns):
            issue("missing_required_field", index, record_id, (c for c in columns if row[c] is None or row[c] == ""))
            data.issues.append({"table": table, "code": "missing_required_field", "record_id": record_id})
        if table == "agent_runs" and (
            not isinstance(row.get("steps"), list) or any(not isinstance(step, dict) for step in row["steps"])
        ):
            issue("malformed_steps", index, record_id, ("steps",))
            malformed.add(record_id)
            data.issues.append({"table": table, "code": "malformed_steps", "record_id": record_id})
        if record_id in conflicting:
            if row not in conflicting[record_id]:
                conflicting[record_id].append(row)
        elif record_id not in unique:
            unique[record_id] = row
        elif unique[record_id] != row:
            conflicting[record_id] = [unique.pop(record_id), row]
            data.issues.append({"table": table, "code": "conflicting_record_id", "record_id": record_id})
    data.tables[table] = [row for record_id, row in unique.items() if record_id not in malformed]
    data.conflicts[table] = (
        [row for group in conflicting.values() for row in group]
        + [row for record_id, row in unique.items() if record_id in malformed]
    )
    if len(data.issues) == issues_before:
        data.available.add(table)


def load_exports(path: Path, *, analysis: bool = False, require_approval: bool = False) -> ExportData:
    """Load only the whitelisted files directly inside an exports directory."""
    path = Path(path)
    if path.name.casefold() != "exports" or path.is_symlink():
        raise ValueError("Supply the exports directory.")
    root = path.resolve(strict=True)
    if (
        root.name.casefold() != "exports"
        or not root.is_dir()
        or any(part.casefold() == "ground_truth" for part in root.parts)
    ):
        raise ValueError("Supply the exports directory.")

    tables = TABLES | ANALYSIS_TABLES if analysis else TABLES
    data = ExportData(tables={table: [] for table in tables}, conflicts={table: [] for table in tables})
    metadata = _load_file(root, "export_metadata.json", "export_metadata", data, _read_metadata)
    if metadata is not None:
        data.metadata = metadata
        data.cutoff = data.time("export_metadata", metadata.get("data_cutoff"))
        if data.cutoff is not None:
            data.available.add("export_metadata")
        else:
            data.issues.append({"table": "export_metadata", "code": "invalid_cutoff", "detail": "data_cutoff"})

    declared = data.metadata.get("source_completeness")
    for table, (filename, columns) in CONVERSATION_TABLES.items():
        # A file that is declared but absent must be reported as missing.
        if (root / filename).exists() or (root / filename).is_symlink() or (
                isinstance(declared, dict) and {table, filename} & declared.keys()):
            tables = tables | {table: (filename, columns)}
            data.tables[table], data.conflicts[table] = [], []
    for table, (filename, columns) in tables.items():
        rows = _load_file(root, filename, table, data, lambda source: _read_rows(source, filename, columns))
        if rows is not None:
            _read_table(data, table, rows, columns)
            if table not in data.available:
                data.files[filename]["status"] = "partially_valid"
    apply_accounts(data)
    if analysis:
        data.cost_parameters = _load_file(root, "cost_parameters.json", "cost_parameters", data, _read_metadata)
        data.experiment_manifest = _load_file(root, "experiment_manifest.json", "experiment_manifest", data,
                                              _read_metadata)
    data.reviewed_synthetic_fixture = identify_exports(root, data.metadata, EXPORT_FILENAMES, data.files)
    if not data.reviewed_synthetic_fixture:
        # Reading rows does not establish complete source coverage.
        data.metadata.setdefault("source_completeness", {})
    if "source_completeness" in data.metadata:
        data.completeness = normalize_completeness(data.metadata["source_completeness"], _FILENAMES)
        data.metadata["source_completeness_as_declared"] = data.metadata["source_completeness"]
        data.metadata["source_completeness"] = dict(data.completeness.states)
        for item in data.completeness.review():
            data.issues.append({"table": "export_metadata", **item})
    if require_approval:
        from pilot.approval import approval_lineage, read_approval

        data.intake_approval = read_approval(root, required=not data.reviewed_synthetic_fixture)
        data.intake_lineage = approval_lineage(data.intake_approval)
        if data.intake_approval is not None:
            expected = data.intake_approval["input_files"]
            if any(info.get("sha256") != expected.get(name, {}).get("sha256")
                   for name, info in data.files.items()):
                raise ValueError("An export changed as it was loaded. Use a verified approved snapshot.")
    return data
