"""Prepare fixed synthetic reply variations for the two hosted readers."""

import csv
from pathlib import Path
from shutil import copyfile

from evaluator.exports import TABLES


DATASETS = Path(__file__).resolve().parents[1] / "datagen" / "datasets"
VARIATIONS = {
    "wrong_port": ("S28", "RSP-S28-AI1", "The vessel has departed. The current Antwerp ETA is 16 March at 11:00 local time."),
    "omitted_eta": ("S28", "RSP-S28-AI1", "The vessel has departed."),
    "wrong_actor": ("S33", "RSP-S33-AI1", "The vessel has departed. The revised arrival estimate is 17 March at 12:00 UTC. I opened case CAS-S33."),
}


def prepare():
    """Copy only operational files and replace one sent reply in each variation."""
    allowed = {filename for filename, _ in TABLES.values()} | {
        "export_metadata.json", "ai_invoice.csv", "staffing.csv", "rollout_log.csv", "cost_parameters.json",
    }
    for variation, (scenario, response_id, message) in VARIATIONS.items():
        source = DATASETS / "scenarios" / scenario / "exports"
        target = DATASETS / "provider_smoke" / variation / "exports"
        with (source / "responses.csv").open(encoding="utf-8", newline="") as stream:
            responses = csv.DictReader(stream)
            fieldnames = responses.fieldnames
            rows = list(responses)
        matching = [row for row in rows if row["response_id"] == response_id]
        if len(matching) != 1:
            raise ValueError(f"{scenario} must contain one response with ID {response_id}.")
        matching[0]["message_text"] = message
        if variation == "wrong_actor":
            # The human opened CAS-S33 at 12:00 UTC, before this first-person claim.
            matching[0]["sent_at"] = "2026-03-09T12:01:00+00:00"
            matching[0]["case_id"] = "CAS-S33"
        target.mkdir(parents=True, exist_ok=True)
        for item in source.iterdir():
            if item.name in allowed and item.name != "responses.csv":
                copyfile(item, target / item.name)
        with (target / "responses.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fieldnames, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        print(f"Prepared {variation} from {scenario}.")


if __name__ == "__main__":
    prepare()
