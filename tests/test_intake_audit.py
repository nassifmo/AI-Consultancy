"""Version 2 approvals bound to the exact source revision, and the reopen/audit operation."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evaluator.__main__ import main as evaluator_main
from evaluator.analysis import analyze_exports
from evaluator.verification import verify_exports
from pilot.__main__ import main as pilot_main
from pilot.approval import (
    APPROVAL_FILENAME,
    LEGACY_UNVERIFIED,
    NORMALIZED_EXTRACT,
    PREPARED_SOURCE,
    _approval_id,
    _json_bytes,
    approve_exports,
    audit_for_evaluation,
    audit_approval,
    intake_fingerprints,
    read_approval,
    source_fingerprints,
)
from pilot.importing import import_source


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "pilot" / "examples" / "renamed_shipment"
SCENARIO = ROOT / "datagen" / "datasets" / "scenarios" / "S32" / "exports"
POLICY = json.loads((ROOT / "evaluator" / "policy.json").read_text(encoding="utf-8"))


def prepare(folder):
    mapping = json.loads((EXAMPLE / "profile.json").read_text(encoding="utf-8"))
    return Path(import_source(EXAMPLE / "source", mapping, Path(folder) / "imports")["exports_path"])


def approve(exports, folder, **kwargs):
    return approve_exports(exports, Path(folder) / "approved", reviewer="Fixture reviewer",
                           note="Reviewed the synthetic mapping.", **kwargs)


class VersionTwoApprovalTests(unittest.TestCase):
    def test_prepared_source_is_bound_copied_and_audited(self):
        with TemporaryDirectory() as folder:
            exports = prepare(folder)
            approved = approve(exports, folder, expected_files=intake_fingerprints(exports),
                               expected_sources=source_fingerprints(exports))
            record = approved["approval"]
            self.assertEqual((record["schema_version"], record["lineage"]), ("2.0", PREPARED_SOURCE))
            bundle = Path(approved["exports_path"]).parent
            manifest = (bundle / "audit" / "audit_manifest.json").read_bytes()
            self.assertEqual(record["audit_manifest"]["sha256"], sha256(manifest).hexdigest())
            self.assertEqual(record["audit_manifest"]["path"], "../audit/audit_manifest.json")
            sources = json.loads(manifest)["source_files"]
            self.assertIn("profile.json", sources)
            self.assertTrue(any(name.startswith("raw/") for name in sources))
            preparation = json.loads((bundle / "audit" / "preparation.json").read_text())
            self.assertEqual(set(preparation["export_manifest"]) - {APPROVAL_FILENAME},
                             set(preparation["export_manifest"]))
            result = audit_approval(approved["exports_path"])
            self.assertEqual((result["source_audit"], result["problems"]), ("verified", []))
            self.assertFalse((Path(approved["exports_path"]) / "audit").exists())

    def test_stale_preview_refuses_approval_for_each_kind_of_change(self):
        for target in ("raw", "profile.json", "preparation.json", "export"):
            with self.subTest(target=target), TemporaryDirectory() as folder:
                exports = prepare(folder)
                files, sources = intake_fingerprints(exports), source_fingerprints(exports)
                bundle = exports.parent
                if target == "raw":
                    path = next((bundle / "raw").iterdir())
                elif target == "export":
                    path = exports / "enquiries.csv"
                else:
                    path = bundle / target
                path.write_bytes(path.read_bytes() + b"\n")
                with self.assertRaises(ValueError):
                    approve(exports, folder, expected_files=files, expected_sources=sources)

    def test_changed_or_missing_audit_files_fail_the_full_source_audit(self):
        for change in ("modify_raw", "delete_raw", "modify_profile", "modify_preparation", "extra_raw",
                       "modify_manifest", "delete_audit"):
            with self.subTest(change=change), TemporaryDirectory() as folder:
                exports = Path(approve(prepare(folder), folder)["exports_path"])
                audit = exports.parent / "audit"
                raw = next((audit / "raw").iterdir())
                if change == "modify_raw":
                    raw.write_bytes(raw.read_bytes() + b" ")
                elif change == "delete_raw":
                    raw.unlink()
                elif change == "modify_profile":
                    (audit / "profile.json").write_text("{}")
                elif change == "modify_preparation":
                    (audit / "preparation.json").write_text("{}")
                elif change == "extra_raw":
                    (audit / "raw" / "added.csv").write_text("x")
                elif change == "delete_audit":
                    shutil.rmtree(audit)
                else:
                    (audit / "audit_manifest.json").write_text("{}")
                result = audit_approval(exports)
                self.assertEqual(result["source_audit"], "failed")
                self.assertTrue(result["problems"])
                with self.assertRaisesRegex(ValueError, "Source audit failed"):
                    audit_for_evaluation(exports)
                # The evaluator stays exports-only: evaluation still verifies the exports.
                verify_exports(exports, POLICY)

    def test_changed_exports_or_reviewer_record_fail_in_every_mode(self):
        with TemporaryDirectory() as folder:
            prepared = Path(approve(prepare(folder), folder)["exports_path"])
            normalized = Path(approve(SCENARIO, Path(folder) / "n")["exports_path"])
            detached = Path(folder) / "detached" / "exports"
            shutil.copytree(prepared, detached)
            for exports in (prepared, normalized, detached):
                with self.subTest(exports=exports.parent.name):
                    original = (exports / "enquiries.csv").read_bytes()
                    (exports / "enquiries.csv").write_bytes(original + b"\n")
                    with self.assertRaises(ValueError):
                        audit_approval(exports)
                    with self.assertRaises(ValueError):
                        verify_exports(exports, POLICY)
                    (exports / "enquiries.csv").write_bytes(original)
                    record = json.loads((exports / APPROVAL_FILENAME).read_text())
                    record["reviewer"] = "Someone else"
                    (exports / APPROVAL_FILENAME).write_text(json.dumps(record))
                    with self.assertRaisesRegex(ValueError, "fingerprint"):
                        read_approval(exports)

    def test_relocated_bundle_still_audits(self):
        with TemporaryDirectory() as folder:
            exports = Path(approve(prepare(folder), folder)["exports_path"])
            moved = Path(folder) / "elsewhere" / "copy"
            shutil.copytree(exports.parent, moved)
            shutil.rmtree(exports.parent)
            self.assertEqual(audit_approval(moved / "exports")["source_audit"], "verified")
            shutil.rmtree(moved / "audit")
            with self.assertRaisesRegex(ValueError, "audit directory is missing"):
                audit_for_evaluation(moved / "exports")

    def test_detached_normalized_and_legacy_lineages(self):
        with TemporaryDirectory() as folder:
            detached = Path(folder) / "detached" / "exports"
            shutil.copytree(approve(prepare(folder), folder)["exports_path"], detached)
            result = audit_approval(detached)
            self.assertEqual((result["lineage"], result["source_audit"]), (PREPARED_SOURCE, "unavailable"))
            self.assertIn("Source audit unavailable", result["problems"][0])
            config = {"bootstrap_resamples": 100}
            analysis = analyze_exports(detached, POLICY, config, intake_audit=audit_for_evaluation(detached))
            replay = analyze_exports(detached, POLICY, config, intake_audit=audit_for_evaluation(detached))
            self.assertEqual(analysis["run_provenance"]["intake_audit"], result)
            self.assertEqual(analysis["run_provenance"]["run_id"], replay["run_provenance"]["run_id"])
            self.assertTrue(any("unavailable" in note for note in analysis["limitations"]))

            normalized = approve(SCENARIO, Path(folder) / "n")
            self.assertEqual(normalized["lineage"], NORMALIZED_EXTRACT)
            self.assertIsNone(normalized["approval"]["audit_manifest"])
            result = audit_approval(normalized["exports_path"])
            self.assertEqual(result["source_audit"], "not_applicable")
            self.assertEqual(result["lineage_label"], "Normalized extract is the source of record.")

            legacy = Path(folder) / "legacy" / "exports"
            shutil.copytree(SCENARIO, legacy)
            record = {"schema_version": "1.0", "approved_at": "2026-11-20T10:00:00+00:00",
                      "reviewer": "Earlier reviewer", "review_note": "Version 1 review.", "decisions": [],
                      "limitations": [], "input_files": intake_fingerprints(legacy), "preparation": {}}
            record["approval_id"] = _approval_id(record)
            (legacy / APPROVAL_FILENAME).write_bytes(_json_bytes(record))
            result = audit_approval(legacy)
            self.assertEqual((result["lineage"], result["source_audit"]), (LEGACY_UNVERIFIED, "legacy_unverified"))
            self.assertEqual(verify_exports(legacy, POLICY)["intake_lineage"], LEGACY_UNVERIFIED)

    def test_cli_audit_and_approve(self):
        with TemporaryDirectory() as folder:
            exports = prepare(folder)
            out = StringIO()
            with redirect_stdout(out):
                pilot_main(["approve", "--source", str(exports), "--output", str(Path(folder) / "approved"),
                            "--reviewer", "CLI reviewer", "--note", "Reviewed."])
            approved = json.loads(out.getvalue())
            self.assertEqual(approved["lineage"], PREPARED_SOURCE)
            with redirect_stdout(out := StringIO()):
                pilot_main(["inspect-exports", "--source", str(exports)])
            self.assertEqual(approved["approval"]["measurements"], json.loads(out.getvalue())["measurements"])
            out = StringIO()
            with redirect_stdout(out):
                pilot_main(["audit", "--source", approved["exports_path"]])
            self.assertEqual(json.loads(out.getvalue())["source_audit"], "verified")
            evaluator_args = ["evaluator", "--exports", approved["exports_path"]]
            with redirect_stdout(out := StringIO()), patch("sys.argv", evaluator_args):
                self.assertEqual(evaluator_main(), 0)
            self.assertEqual(json.loads(out.getvalue())["intake_source_audit"]["source_audit"], "verified")
            raw = next((Path(approved["exports_path"]).parent / "audit" / "raw").iterdir())
            raw.write_bytes(b"changed")
            with redirect_stdout(StringIO()), self.assertRaises(SystemExit) as stop:
                pilot_main(["audit", "--source", approved["exports_path"]])
            self.assertEqual(stop.exception.code, 1)
            with (redirect_stderr(err := StringIO()), patch("sys.argv", [*evaluator_args, "--analyze"]),
                  self.assertRaises(SystemExit) as stop):
                evaluator_main()
            self.assertEqual(stop.exception.code, 2)
            self.assertIn("Source audit failed", err.getvalue())

    def test_evaluator_reads_only_exports_of_an_audited_bundle(self):
        with TemporaryDirectory() as folder:
            exports = Path(approve(prepare(folder), folder)["exports_path"]).resolve()
            open_path, opened = Path.open, []

            def audited(path, *args, **kwargs):
                if path.resolve().is_relative_to(exports.parent):
                    opened.append(path.resolve())
                return open_path(path, *args, **kwargs)

            with patch.object(Path, "open", audited):
                verify_exports(exports, POLICY)
                analysis = analyze_exports(exports, POLICY, {"bootstrap_resamples": 100})
            self.assertTrue(opened)
            self.assertTrue(all(path.parent == exports for path in opened))
            self.assertEqual(analysis["run_provenance"]["intake_audit"]["source_audit"], "not_checked")


if __name__ == "__main__":
    unittest.main()
