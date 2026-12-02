"""Build a synthetic variant of the clean demo whose declared split does not match the allocations.

    python -m qa.allocation_mismatch [--source DIR] [--out DIR]

The variant copies the demo exports and changes only the experiment manifest's planned
probabilities (0.90/0.05/0.05 instead of the generator's split). The allocation roster no longer
matches the declared design, so every pair's comparison is blocked. It lets the app and the browser
walkthrough show a failed allocation check. Synthetic and illustrative only.
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "datagen" / "datasets" / "release_1" / "demo" / "exports"
OUT = ROOT / "datagen" / "datasets" / "release_1" / "allocation_mismatch" / "exports"
DECLARED = {"human_baseline": "0.90", "agent_v1": "0.05", "agent_v2": "0.05"}


def build(source: Path = SOURCE, out: Path = OUT) -> Path:
    manifest_path = source / "experiment_manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError("Build the demo first: python -m datagen.build_datasets --out-root "
                                "datagen/datasets/release_1 demo")
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(source, out)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    renamed = {experiment["experiment_id"]: experiment["experiment_id"] + "-MISMATCH"
               for experiment in manifest["experiments"]}
    for experiment in manifest["experiments"]:
        experiment["experiment_id"] = renamed[experiment["experiment_id"]]
        for block in experiment["blocks"]:
            block["probabilities"] = {arm: DECLARED.get(arm, block["probabilities"][arm])
                                      for arm in block["probabilities"]}
    (out / "experiment_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    # Rename the experiment in place so every other byte (including CSV line endings) is unchanged.
    allocations = (out / "allocations.csv").read_bytes()
    for old, new in renamed.items():
        allocations = allocations.replace(f",{old},".encode(), f",{new},".encode())
    (out / "allocations.csv").write_bytes(allocations)
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    print(f"wrote {build(args.source, args.out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
