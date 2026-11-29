"""Publish and verify the reviewed revision of a shipment intake."""

from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from evaluator.exports import EXPORT_FILENAMES, _read_json


APPROVAL_FILENAME = "intake_approval.json"
REVIEW_INPUTS = (EXPORT_FILENAMES | {"service_rules.yaml"}) - {APPROVAL_FILENAME}
REQUIRED_INPUTS = {"export_metadata.json", "enquiries.csv"}
MAX_INPUT_BYTES = 100 * 1024**2
MAX_SNAPSHOT_BYTES = 300 * 1024**2
MAX_APPROVAL_BYTES = 2 * 1024**2
AUDIT_DIR = "audit"
AUDIT_MANIFEST = "audit_manifest.json"
PREPARATION_FILES = ("profile.json", "preparation.json")
MAX_RAW_FILES = 64

# Lineage labels shown with every approval.
PREPARED_SOURCE = "prepared_source"  # mapped company files, profile and preparation bound to the exports
NORMALIZED_EXTRACT = "normalized_extract"  # a canonical export supplied directly is the source of record
LEGACY_UNVERIFIED = "legacy_unverified"  # version 1 approval: exports fingerprinted, raw lineage unverified
LINEAGE_LABELS = {
    PREPARED_SOURCE: "Prepared from mapped source files; source audit material is bound to this approval.",
    NORMALIZED_EXTRACT: "Normalized extract is the source of record.",
    LEGACY_UNVERIFIED: "Legacy approval: export files verified, raw source lineage unverified.",
}


def _json_bytes(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def _exports_root(exports_path):
    path = Path(exports_path)
    if path.name.casefold() != "exports" or path.is_symlink() or not path.is_dir():
        raise ValueError("Supply a regular exports directory for intake review.")
    root = path.resolve(strict=True)
    if root.name.casefold() != "exports" or any(part.casefold() == "ground_truth" for part in root.parts):
        raise ValueError("Benchmark answers cannot supply intake evidence.")
    return root


def _direct_file(root, name, limit):
    path = root / name
    if path.is_symlink():
        raise ValueError(f"{name} must be a regular file directly inside exports.")
    if not path.exists():
        return None
    resolved = path.resolve(strict=True)
    if resolved.parent != root or resolved.name != name or not resolved.is_file():
        raise ValueError(f"{name} must be a regular file directly inside exports.")
    with resolved.open("rb") as stream:
        payload = stream.read(limit + 1)
    if len(payload) > limit:
        raise ValueError(f"{name} exceeds the intake review size limit.")
    return payload


def _snapshot(root, *, retain=False):
    fingerprints, contents = {}, {}
    total = 0
    for name in sorted(REVIEW_INPUTS):
        payload = _direct_file(root, name, min(MAX_INPUT_BYTES, MAX_SNAPSHOT_BYTES - total))
        if payload is None:
            continue
        total += len(payload)
        fingerprints[name] = {"sha256": sha256(payload).hexdigest(), "bytes": len(payload)}
        if retain:
            contents[name] = payload
    if not REQUIRED_INPUTS <= fingerprints.keys():
        raise ValueError("Approving an intake requires export_metadata.json and enquiries.csv.")
    return fingerprints, contents


def _review_text(value, label, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"Supply {label} up to {limit:,} characters for intake approval.")
    return value.strip()


def _review_fields(reviewer, note, decisions, limitations):
    if not isinstance(decisions, (list, tuple)) or not all(isinstance(decision, dict) for decision in decisions):
        raise ValueError("Intake review decisions must be a list of records.")
    if not isinstance(limitations, (list, tuple)):
        raise ValueError("Intake limitations must be a list of review notes.")
    return {
        "reviewer": _review_text(reviewer, "the reviewer", 120),
        "review_note": _review_text(note, "a review note", 4000),
        "decisions": list(decisions),
        "limitations": [_review_text(item, "each limitation", 2000) for item in limitations],
    }


def _source_bundle_fingerprints(root, *, retain=False):
    """Fingerprints of the prepared bundle that produced these exports, or None.

    A prepared bundle sits beside exports/ with profile.json, preparation.json and raw/.
    The preparation record must bind its source digests to the raw files and its export
    digests to the exports being approved; otherwise the review would not describe these bytes.
    """
    bundle = root.parent
    present = [name for name in PREPARATION_FILES if (bundle / name).exists() or (bundle / name).is_symlink()]
    if not present and not (bundle / "raw").exists():
        return None, {}
    if len(present) != len(PREPARATION_FILES):
        raise ValueError("The prepared bundle is incomplete. Prepare the source again before approval.")
    fingerprints, contents, total = {}, {}, 0
    for name in PREPARATION_FILES:
        payload = _direct_file(bundle, name, MAX_INPUT_BYTES)
        fingerprints[name] = {"sha256": sha256(payload).hexdigest(), "bytes": len(payload)}
        contents[name] = payload
    raw = bundle / "raw"
    if raw.is_symlink() or not raw.is_dir():
        raise ValueError("The prepared bundle needs a regular raw/ directory.")
    raw_root = raw.resolve(strict=True)
    entries = sorted(raw_root.iterdir())
    if len(entries) > MAX_RAW_FILES:
        raise ValueError("The prepared bundle has too many raw files.")
    for path in entries:
        payload = _direct_file(raw_root, path.name, min(MAX_INPUT_BYTES, MAX_SNAPSHOT_BYTES - total))
        total += len(payload)
        fingerprints[f"raw/{path.name}"] = {"sha256": sha256(payload).hexdigest(), "bytes": len(payload)}
        contents[f"raw/{path.name}"] = payload
    preparation = _read_json(contents["preparation.json"].decode("utf-8"))
    if not isinstance(preparation, dict):
        raise ValueError("The preparation record has an unsupported format.")
    declared = {item.get("filename"): {"sha256": item.get("sha256"), "bytes": item.get("bytes")}
                for item in preparation.get("source_manifest", ()) if isinstance(item, dict)}
    actual = {name[len("raw/"):]: value for name, value in fingerprints.items() if name.startswith("raw/")}
    if declared != actual:
        raise ValueError("The raw source files no longer match the preparation record.")
    if not isinstance(preparation.get("export_manifest"), dict):
        raise ValueError("This preparation predates export binding. Prepare the source again before approval.")
    exports, _ = _snapshot(root)
    produced = {name: value for name, value in exports.items() if name in preparation["export_manifest"]}
    if produced != preparation["export_manifest"] or set(preparation["export_manifest"]) - exports.keys():
        raise ValueError("The exports no longer match the preparation record.")
    return fingerprints, (contents if retain else {})


def source_fingerprints(exports_path):
    """Bind a review to the exact mapped sources, profile and preparation record, when present."""
    fingerprints, _ = _source_bundle_fingerprints(_exports_root(exports_path))
    return fingerprints


def _approval_id(record):
    return "approved-" + sha256(_json_bytes(record)).hexdigest()[:24]


def intake_fingerprints(exports_path):
    """Bind a review to the exact inputs it inspected."""
    fingerprints, _ = _snapshot(_exports_root(exports_path))
    return fingerprints


def read_approval(exports_path, *, required=False):
    """Read a local approval record and verify that the supplied files match it."""
    root = _exports_root(exports_path)
    payload = _direct_file(root, APPROVAL_FILENAME, MAX_APPROVAL_BYTES)
    if payload is None:
        if required:
            raise ValueError("This intake must be reviewed and approved before evaluation.")
        return None

    record = _read_json(payload.decode("utf-8"))
    fields = {"schema_version", "approved_at", "reviewer", "review_note", "decisions",
              "limitations", "input_files", "preparation"}
    version = record.get("schema_version") if isinstance(record, dict) else None
    expected = fields | {"approval_id"} | ({"lineage", "audit_manifest"} if version == "2.0" else set())
    if not isinstance(record, dict) or version not in {"1.0", "2.0"} or set(record) != expected:
        raise ValueError("The intake approval record has an unsupported format.")
    if version == "2.0" and (record["lineage"] not in {PREPARED_SOURCE, NORMALIZED_EXTRACT} or (
            record["lineage"] == PREPARED_SOURCE) != isinstance(record["audit_manifest"], dict)):
        raise ValueError("The intake approval record has an unsupported lineage.")
    instant = record["approved_at"]
    if not isinstance(instant, str) or datetime.fromisoformat(instant).utcoffset() is None:
        raise ValueError("The intake approval needs a timestamp with an offset.")
    _review_fields(record["reviewer"], record["review_note"], record["decisions"], record["limitations"])
    if not isinstance(record["preparation"], dict):
        raise ValueError("The intake approval has an invalid source preparation reference.")
    if record["approval_id"] != _approval_id({key: value for key, value in record.items() if key != "approval_id"}):
        raise ValueError("The intake approval record fingerprint does not match.")
    actual, _ = _snapshot(root)
    if record["input_files"] != actual:
        raise ValueError("The export files have changed since intake approval.")
    return record


def approval_lineage(record):
    """The lineage label for an approval record (see LINEAGE_LABELS)."""
    if record is None:
        return None
    return record["lineage"] if record.get("schema_version") == "2.0" else LEGACY_UNVERIFIED


def approve_exports(exports_path, output_dir, *, reviewer, note, decisions=(), limitations=(), expected_files=None,
                    expected_sources=None):
    """Save the review, the exact export bytes and the bound audit material as an approved revision.

    ``expected_files`` and ``expected_sources`` are the fingerprints captured when the review
    started; approval is refused if the exports, mapped sources, profile or preparation record
    changed since then.
    """
    root = _exports_root(exports_path)
    review = _review_fields(reviewer, note, decisions, limitations)
    inputs, contents = _snapshot(root, retain=True)
    if expected_files is not None and inputs != expected_files:
        raise ValueError("The export files changed during intake review. Review the current files before approving.")
    sources, source_contents = _source_bundle_fingerprints(root, retain=True)
    if expected_sources is not None and sources != expected_sources:
        raise ValueError("The mapped sources, profile or preparation changed during review. Review them again.")
    metadata = _read_json(contents["export_metadata.json"].decode("utf-8-sig"))
    if not isinstance(metadata, dict):
        raise ValueError("The export metadata must be a JSON object.")
    preparation = {
        key: metadata[key] for key in ("preparation_id", "source_profile_id", "source_profile_version")
        if isinstance(metadata.get(key), str)
    }
    audit_manifest = audit_bytes = None
    if sources is not None:
        audit_bytes = _json_bytes({"schema_version": "1.0", "export_files": inputs, "source_files": sources,
                                   "preparation": preparation})
        audit_manifest = {"path": f"../{AUDIT_DIR}/{AUDIT_MANIFEST}",
                          "sha256": sha256(audit_bytes).hexdigest(), "bytes": len(audit_bytes)}
    record = {"schema_version": "2.0", "approved_at": datetime.now(UTC).isoformat(),
              **review, "input_files": inputs, "preparation": preparation,
              "lineage": PREPARED_SOURCE if sources is not None else NORMALIZED_EXTRACT,
              "audit_manifest": audit_manifest}
    approval_id = _approval_id(record)
    record["approval_id"] = approval_id
    approved_bytes = _json_bytes(record)
    if len(approved_bytes) > MAX_APPROVAL_BYTES:
        raise ValueError("The intake approval exceeds the 2 MiB review size limit.")

    parent = Path(output_dir)
    if parent.is_symlink():
        raise ValueError("Use a regular destination for approved intake bundles.")
    parent = parent.resolve()
    if parent.is_relative_to(root):
        raise ValueError("Store an approved intake beside its source exports directory.")
    parent.mkdir(parents=True, exist_ok=True)
    destination = parent / approval_id
    with TemporaryDirectory(dir=parent, prefix=".approving-") as temporary:
        staging = Path(temporary) / "bundle"
        approved_exports = staging / "exports"
        approved_exports.mkdir(parents=True)
        for name, payload in contents.items():
            (approved_exports / name).write_bytes(payload)
        (approved_exports / APPROVAL_FILENAME).write_bytes(approved_bytes)
        if audit_bytes is not None:
            audit = staging / AUDIT_DIR
            (audit / "raw").mkdir(parents=True)
            for name, payload in source_contents.items():
                (audit / name).write_bytes(payload)
            (audit / AUDIT_MANIFEST).write_bytes(audit_bytes)
        if destination.exists() or destination.is_symlink():
            raise FileExistsError("This intake approval destination is already occupied.")
        staging.rename(destination)
    return {"approval_id": approval_id, "exports_path": str(destination / "exports"), "approval": record,
            "lineage": record["lineage"]}


def audit_approval(exports_path):
    """Reopen an approved intake and check it against its approval record.

    The exports must match in every mode. Source audit status:
    verified (prepared source, audit material intact), failed (audit material changed or missing),
    unavailable (a detached exports-only copy of a prepared approval), not_applicable (the
    normalized extract is the source of record) or legacy_unverified (version 1 approval).
    """
    root = _exports_root(exports_path)
    record = read_approval(root, required=True)  # raises when an approved export changed
    lineage = approval_lineage(record)
    result = {"approval_id": record["approval_id"], "lineage": lineage, "lineage_label": LINEAGE_LABELS[lineage],
              "exports": "verified", "source_audit": None, "problems": []}
    if lineage == LEGACY_UNVERIFIED:
        result["source_audit"] = "legacy_unverified"
        return result
    if lineage == NORMALIZED_EXTRACT:
        result["source_audit"] = "not_applicable"
        return result
    audit = root.parent / AUDIT_DIR
    if not audit.exists() and not audit.is_symlink():
        result["source_audit"] = "unavailable"
        result["problems"].append("Source audit unavailable: this is an exports-only copy of the approval.")
        return result
    problems = result["problems"]
    try:
        if audit.is_symlink() or not audit.is_dir():
            raise ValueError("The audit directory must be a regular directory beside exports/.")
        audit_root = audit.resolve(strict=True)
        manifest_bytes = _direct_file(audit_root, AUDIT_MANIFEST, MAX_APPROVAL_BYTES)
        promised = record["audit_manifest"]
        if manifest_bytes is None or sha256(manifest_bytes).hexdigest() != promised["sha256"]:
            raise ValueError("The audit manifest is missing or does not match the approval record.")
        manifest = _read_json(manifest_bytes.decode("utf-8"))
        for name, expected in sorted(manifest["source_files"].items()):
            folder, _, leaf = name.rpartition("/")
            base = audit_root / folder if folder else audit_root
            try:
                payload = _direct_file(base.resolve(strict=True), leaf, MAX_INPUT_BYTES) if base.is_dir() else None
            except (OSError, ValueError):
                payload = None
            if payload is None:
                problems.append(f"Missing audit file: {name}.")
            elif {"sha256": sha256(payload).hexdigest(), "bytes": len(payload)} != expected:
                problems.append(f"Changed audit file: {name}.")
        on_disk = {f"raw/{path.name}" for path in (audit_root / "raw").iterdir()} if (audit_root / "raw").is_dir() else set()
        for extra in sorted(on_disk - manifest["source_files"].keys()):
            problems.append(f"Unexpected audit file: {extra}.")
        if manifest.get("export_files") != record["input_files"]:
            problems.append("The audit manifest describes different export files.")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        problems.append(str(error))
    result["source_audit"] = "failed" if problems else "verified"
    if problems:
        problems.append("Restore the reviewed files or approve a new revision before marking a run source-verified.")
    return result
