"""Recognize reviewed synthetic data by content, independently of export metadata."""

from functools import lru_cache
import hashlib
import json
from pathlib import Path


MANIFEST = Path(__file__).with_name("synthetic_fixtures.json")


@lru_cache(maxsize=1)
def reviewed_fixtures():
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def snapshot_digest(hashes):
    """Hash the names and exact content digests of a reviewed export."""
    return hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def identify_exports(root, metadata, filenames, loaded):
    """Match a standalone export and reuse fingerprints of the bytes already parsed."""
    if metadata.get("dataset_origin") != "synthetic" or any(metadata.get(key) for key in (
        "preparation_id", "source_profile_id", "source_profile_version",
        "declared_source_completeness", "quality_preparation",
    )):
        return None
    if any(path.exists() or path.is_symlink() for path in (
        root / "intake_approval.json", *(root.parent / name for name in ("preparation.json", "profile.json", "raw")),
    )):
        return None

    fingerprints = {}
    try:
        for name in filenames:
            if name in loaded and loaded[name]["sha256"]:
                fingerprints[name] = loaded[name]["sha256"]
                continue
            path = root / name
            if path.is_symlink():
                return None
            if not path.exists():
                continue
            if not path.is_file() or name in loaded:
                return None  # A file appeared or changed while the export was loaded.
            with path.open("rb") as stream:
                fingerprints[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        return None
    digest = snapshot_digest(fingerprints)
    return reviewed_fixtures()["exports"].get(digest)


def reviewed_replay_suite(contents):
    """A hosted custom suite must match the bytes independently reviewed in Git."""
    digest = hashlib.sha256(contents).hexdigest()
    return reviewed_fixtures()["replay_suites"].get(digest)
