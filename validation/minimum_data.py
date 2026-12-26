"""Show which company files and columns the evaluator needs, using the synthetic 'tiny' exports.

Each case removes files or blanks columns from a temporary copy, then verifies it with the local reader.

usage: python validation/minimum_data.py [ollama_model]   (run from the repository root)
"""
from collections import Counter
import csv
import json
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, ".")
from evaluator.claim_reader import OllamaClaimReader  # noqa: E402
from evaluator.exports import TABLES, load_exports  # noqa: E402
from evaluator.verification import verify_loaded  # noqa: E402

SOURCE = Path("datagen/datasets/tiny/exports")
POLICY = json.loads(Path("evaluator/policy.json").read_text(encoding="utf-8"))
MODEL = sys.argv[1] if len(sys.argv) > 1 else "qwen2.5:7b-instruct"

FINANCE = ["cost_parameters.json", "staffing.csv", "ai_invoice.csv"]
EFFORT = FINANCE + ["agent_work.csv"]
MINIMUM = EFFORT + ["agent_runs.json", "rollout_log.csv"]  # leaves CRM, shipments and tracking
CLAIMS = ["claimed_status", "claimed_eta"]

# name, files removed, columns blanked, whether recorded time is confirmed as visibility time
CASES = [
    ("all files", [], {}, True),
    ("no finance files", FINANCE, {}, True),
    ("also no staff time", EFFORT, {}, True),
    ("also no AI agent logs or rollout log (minimum files)", MINIMUM, {}, True),
    ("minimum, no tracking file", MINIMUM + ["tracking_events.json"], {}, True),
    ("minimum, no tracking or shipments (CRM only)", MINIMUM + ["tracking_events.json", "shipments.csv"], {}, True),
    ("minimum, recorded time not confirmed", MINIMUM, {}, False),
    ("minimum, no claimed_* columns", MINIMUM, {"responses.csv": CLAIMS}, True),
    ("minimum, also no shipment_reference on replies", MINIMUM,
     {"responses.csv": CLAIMS + ["shipment_reference"]}, True),
    ("minimum, no reply purpose", MINIMUM, {"responses.csv": ["purpose"]}, True),
    ("minimum, no enquiry type", MINIMUM, {"enquiries.csv": ["enquiry_type"]}, True),
]


def blank(path, columns):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        row.update(dict.fromkeys(columns, ""))
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def run(removed, blanked, confirmed):
    with tempfile.TemporaryDirectory() as folder:
        exports = Path(folder) / "exports"
        shutil.copytree(SOURCE, exports)
        for name in removed:
            (exports / name).unlink()
        for name, columns in blanked.items():
            blank(exports / name, columns)
        path = exports / "export_metadata.json"
        metadata = json.loads(path.read_text(encoding="utf-8"))
        if confirmed:
            metadata["tracking_creation_visibility_ref"] = "synthetic test agreement"
        metadata["source_completeness"] = {
            table: "complete" for table, (name, _) in TABLES.items() if name not in removed}
        path.write_text(json.dumps(metadata), encoding="utf-8")
        data = load_exports(exports, require_approval=False)
        reader = OllamaClaimReader(MODEL, max_reads=400)
        return Counter(row["outcome"]["state"] for row in verify_loaded(data, POLICY, claim_reader=reader)["enquiries"])


if __name__ == "__main__":
    for name, removed, blanked, confirmed in CASES:
        print(f"{name}: {dict(run(removed, blanked, confirmed))}", flush=True)
