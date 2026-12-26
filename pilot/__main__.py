"""Propose a mapping, then prepare, inspect or approve a versioned shipment intake."""

import argparse
import json
from pathlib import Path

from evaluator.reporting import label

from .approval import approve_exports, audit_approval, intake_fingerprints, source_fingerprints
from .first_mapping import MappingReader, person_answers, propose_mapping
from .importing import import_source
from .inspection import inspect_exports, review_limitations


def _propose(options):
    """Write a draft mapping for a person to complete, and print what it rests on."""
    if options.output.exists():
        raise ValueError(f"{options.output} exists and may hold your answers. Choose a new file name.")
    reader = MappingReader(options.ollama_model) if options.ollama_model else None
    if reader is not None and (problem := reader.check_ready()):
        raise ValueError(problem)
    proposal = propose_mapping(options.source, reader, timezone=options.timezone, **person_answers(options.table + options.column),
                               day_first=None if options.day_first is None else options.day_first == "yes")
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(json.dumps(proposal["profile"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for name, item in proposal["files"].items():
        print(f"\n{name}: {label(item['table'] or 'not recognised')}")
        for row in proposal["columns"]:
            if row["file"] == name and (row["column"] or row["required"]):
                print(f"  {row['field']:<26} {row['column'] or 'NOT FOUND':<34} {label(row['chosen_by'] or '')}")
        if spare := proposal["unused_columns"].get(name):
            print(f"  not used: {', '.join(spare)}")
    print(f"\nChecks: {sum(check['state'] == 'passed' for check in proposal['checks'])} of {len(proposal['checks'])} passed")
    for check in proposal["checks"]:
        if check["state"] == "passed":
            continue
        print(f"  {label(check['state']):<12} {check['check']}: {check['passed']:,} of {check['of']:,}. {check['where']}")
    questions = proposal["profile"]["metadata"]["mapping_review"]["questions"]
    print(f"\nOpen questions: {len(questions)}. Write your answers in {options.output}, correct the mapping there if needed, "
          "then run import and approve.")
    for number, item in enumerate(questions, 1):
        print(f"  {number}. {item['question']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["propose", "inspect", "import", "inspect-exports", "approve", "audit"])
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--profile", type=Path, help="Mapping profile for inspect or import.")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--reviewer", help="Reviewer name or identifier for approve.")
    parser.add_argument("--note", help="Reviewed scope and decisions for approve.")
    draft = parser.add_argument_group("propose", "Find a first mapping for files in an unknown format.")
    draft.add_argument("--ollama-model", help="Local model for names that the rules do not know.")
    draft.add_argument("--timezone", help="Time zone of times that do not state one, such as Asia/Beirut.")
    draft.add_argument("--day-first", choices=["yes", "no"], help="Whether 03/04/2026 is 3 April.")
    draft.add_argument("--table", action="append", default=[], metavar="FILE=TABLE", help="What a file holds. Can be repeated.")
    draft.add_argument("--column", action="append", default=[], metavar="FILE:COLUMN=FIELD", help="What a column holds. Can be repeated.")
    options = parser.parse_args(argv)
    if options.action == "propose":
        if options.output is None or options.profile or options.reviewer or options.note:
            parser.error("propose takes --source, --output for the draft and the propose options.")
        try:
            return _propose(options)
        except (OSError, ValueError) as error:
            parser.error(str(error))
    if options.ollama_model or options.timezone or options.day_first or options.table or options.column:
        parser.error("--ollama-model, --timezone, --day-first, --table and --column apply to propose.")
    maps_sources = options.action in {"inspect", "import"}
    writes_bundle = options.action in {"import", "approve"}
    if options.action == "audit" and (options.profile or options.output or options.reviewer or options.note):
        parser.error("audit takes only --source <approved exports>.")
    if maps_sources != (options.profile is not None):
        parser.error("--profile is required for inspect or import and omitted for canonical exports.")
    if writes_bundle != (options.output is not None):
        parser.error("--output is required for import or approve. Inspection only previews.")
    if options.action == "approve" and (options.reviewer is None or options.note is None):
        parser.error("approve requires --reviewer and --note after review.")
    if options.action != "approve" and (options.reviewer is not None or options.note is not None):
        parser.error("--reviewer and --note apply to approve.")
    try:
        if maps_sources:
            profile = json.loads(options.profile.read_text(encoding="utf-8-sig"))
            result = import_source(options.source, profile, options.output)
            result.pop("exports")
        elif options.action == "inspect-exports":
            result = inspect_exports(options.source)
        elif options.action == "audit":
            result = audit_approval(options.source)
            print(json.dumps(result, indent=2, allow_nan=False))
            if result["source_audit"] == "failed":
                raise SystemExit(1)
            return
        else:
            fingerprints = intake_fingerprints(options.source)
            sources = source_fingerprints(options.source)
            inspection = inspect_exports(options.source)
            if inspection["blocking_reasons"]:
                parser.error(" ".join(inspection["blocking_reasons"]))
            result = approve_exports(options.source, options.output, reviewer=options.reviewer, note=options.note,
                                     limitations=review_limitations(inspection), expected_files=fingerprints,
                                     expected_sources=sources, measurements=inspection["measurements"])
        print(json.dumps(result, indent=2, allow_nan=False))
    except (OSError, ValueError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
