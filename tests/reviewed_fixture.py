"""Explicitly identify a test-mutated benchmark in this test process only."""

import hashlib

from evaluator.exports import EXPORT_FILENAMES
from evaluator.synthetic_provenance import reviewed_fixtures, snapshot_digest


def reviewed_fixture(exports):
    hashes = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in exports.iterdir()
              if path.name in EXPORT_FILENAMES}
    reviewed_fixtures()["exports"].setdefault(snapshot_digest(hashes), "in-process-test-fixture")
    return exports
