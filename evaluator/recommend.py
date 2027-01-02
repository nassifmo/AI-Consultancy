"""One command from an approved export and a criteria document to a proposal (components 1 to 6).

It checks every reply, compares the groups, values each alternative, finds the causes of the failures, ranks
the options, and writes a folder:

* ``index.html``: one short page. Each number opens the enquiries behind it, and each enquiry its records.
* ``value.json``, ``causes.json``, ``ranking.json``: the full results. Their fingerprints are in ``manifest.json``.
* ``to_review/``: what people can still settle. They edit these files and give the folder to the next run.

A part that cannot run says why on the page. Nothing is guessed to fill it. The proposal goes to the store of
decisions as a draft, and the company records there what it decides.

The AI is a local model. For our own synthetic data it can also be a hosted one (``openrouter``), which the page then says.
"""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from fields import get_field
from pilot.approval import audit_for_evaluation

from .analysis import analyze_loaded
from .cause_reader import CauseReader
from .causes import SCHEMA_VERSION as CAUSES_VERSION, carry_confirmations, find_causes
from .claim_reader import OllamaClaimReader
from .company_criteria import criteria_sha256, load_criteria, policy_for
from .decision_store import DecisionStore
from .decisions import canonical_hash, verify_bundle
from .exports import load_exports
from .finance_package import load_run_bundle
from .findings import (
    Findings, mistyped_numbers, numbers_read_as_mistyped, open_questions, read_findings, repeats_after_news, sheet, unexplained_case_words,
    units_that_differ, units_then_the_whole, wrong_times_without_a_limit,
)
from .prices import PriceReader, approved_prices, check, draft, private_path, read_sheet
from .one_group import ALL, as_one_group, measures, without_groups
from .ranking import STATUS, STEPS, rank
from .ranking_reader import RankingReader
from .recommend_page import Pages
from .reporting import write_run_bundle
from .value import value
from .verification import Verifier

SCHEMA_VERSION = "recommendation-1.0"
TO_REVIEW = "to_review"
EXAMPLES = Path(__file__).resolve().parents[1] / "fields"


def _json(content) -> bytes:
    return (json.dumps(content, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def _ready(reader):
    if problem := reader.check_ready():
        raise ValueError(f"The local AI cannot run. {problem}")
    return reader


def _only_examples(hosted, data, criteria):
    """A hosted model may read our synthetic data with an example document. The papers of a company stay here."""
    hosted.allow(data)
    known = {criteria_sha256(load_criteria(path)) for path in EXAMPLES.glob("*/criteria.example.yaml")}
    if criteria_sha256(criteria) not in known:
        raise ValueError("A hosted model reads only our example criteria documents. Use a local model (--ollama-model) for this one.")


def _price_sheet(criteria, criteria_path, given, reviewed, ai, rounds, notes):
    """The approved prices, the sheet for Finance, and why there is no value yet."""
    path = given or (reviewed / "prices.json" if reviewed and (reviewed / "prices.json").is_file() else None)
    if path:
        found = read_sheet(path)
        if found["approval"] or given:
            return approved_prices(found, criteria_path), found, None
        check(found, criteria_path)
    elif not criteria.prices and not criteria.rates:
        return None, None, "The criteria document states no prices, so there is no value in money."
    elif (reader := ai(PriceReader, setup=get_field(criteria.field))) is None:
        return None, None, "The price sentences need the local AI (--ollama-model) or an approved price sheet (--prices)."
    else:
        found = rounds(lambda: draft(criteria_path, ai(PriceReader, setup=get_field(criteria.field))))
        notes.append(f"The {'hosted' if getattr(reader, 'provider', None) == 'openrouter' else 'local'} AI read the price sentences. Finance has not approved them yet.")
    return None, found, "Finance has not approved the prices yet, so there is no value in money."


def recommend(exports, criteria_path, *, output_dir, base_policy, today=None, options=None, prices_path=None, staff_price_confirmed=None,
              finance_inputs=None, reviewed=None, model=None, reply_reads=None, config=None, store=None, say=lambda text: None, hosted=None):
    """Run components 1 to 6. Returns (the folder, the stored proposal, the ranking).

    ``today`` names the group that stands for today's way of working. Files without groups need none (``one_group``).
    ``model`` is a local model. ``hosted`` is an ``openrouter.OpenRouter`` instead, for synthetic data only.
    """
    output_dir, reviewed = private_path(Path(output_dir) / "x", "A recommendation").parent, Path(reviewed) if reviewed else None
    if reviewed and not reviewed.is_dir():
        raise ValueError(f"There is no folder {reviewed} with reviewed files.")
    criteria, notes = load_criteria(criteria_path), []
    policy = policy_for(criteria, base_policy)

    def ai(reader_class, **settings):
        if hosted is not None:
            return hosted.reader(reader_class, **settings)
        return _ready(reader_class(model, **settings)) if model else None

    rounds = hosted.in_rounds if hosted is not None else lambda run: run()

    say("1 of 5: checking the files and every reply")
    audit = audit_for_evaluation(exports)
    data = load_exports(exports, analysis=True, require_approval=True)
    field = data.metadata.get("field") or get_field().name
    if criteria.field != field:
        raise ValueError(f"The criteria document is for {criteria.field}, but the export is for {field}.")
    if hosted is not None:
        _only_examples(hosted, data, criteria)
        notes.append(f"The hosted model {hosted.label} read the messages. This is allowed for synthetic data only.")
    answers = reviewed / "open_checks.csv" if reviewed else None
    findings = read_findings(answers, data) if answers and answers.is_file() else None
    if findings is not None and not findings.by_key:
        findings = None  # nobody has answered yet: the same run as without the sheet
    prices, price_sheet, no_value = _price_sheet(criteria, criteria_path, prices_path, reviewed, ai, rounds, notes)

    def read_replies():  # the spending limit bounds a hosted model, the number of questions a local one
        bound = {"max_reads": reply_reads} if reply_reads else {}
        return ai(OllamaClaimReader, setup=get_field(field), **bound) if bound or hosted is not None else None

    result = rounds(lambda: analyze_loaded(data, policy, config, claim_reader=read_replies(), intake_audit=audit, findings=findings))
    if hosted is None and not (model and reply_reads):
        notes.append("Fixed rules checked the replies. The local AI did not read them (--max-claim-reads).")
    bundle = write_run_bundle(output_dir, result, policy)
    analysis, _ = load_run_bundle(bundle)  # from here on, exactly what was published
    if without_groups(analysis):
        analysis = as_one_group(analysis)
        if today or options:
            notes.append(f"The files name no groups, so {' and '.join(filter(None, (today, *(options or ()))))} could not be looked at alone.")
        today, options = ALL, None
        unknown, count = (measures(analysis)["verified_resolution_rate"]["counts"][ALL][key] for key in ("unknown", "n"))
        if count and unknown / count > (limit := analysis["analysis_config"]["unknown_outcome_limit"]):
            notes.append(f"The outcome of {unknown:,} of {count:,} enquiries is unknown ({unknown / count:.1%}, limit {limit:.0%}). "
                         "Use the range beside each rate, and settle the open checks first.")
    elif today is None:
        groups = sorted({row["assigned_arm"] for row in analysis["episodes"] if row["assigned_arm"]})
        raise ValueError(f"The files name groups. Say which one is today's way of working (--today): {', '.join(groups)}.")

    say("2 of 5: the value of each option")
    settings = {"evidence": price_sheet["approval"]["evidence"], "staff_price_confirmed": staff_price_confirmed,
                "finance_inputs": finance_inputs} if prices else {}
    worth = value(analysis, prices, today=today, options=options, **settings) if prices else None

    say("3 of 5: why handling failed")
    tolerance = prices["eta_hours"].tolerance_hours if prices and "eta_hours" in prices else None
    causes = rounds(lambda: find_causes(analysis, data, policy, eta_tolerance_hours=tolerance, findings=findings,
                                        reader=ai(CauseReader, setup=get_field(field))))
    earlier = reviewed / "causes.json" if reviewed else None
    if earlier and earlier.is_file():
        confirmed = json.loads(earlier.read_text(encoding="utf-8"))
        if confirmed.get("schema_version") != CAUSES_VERSION:
            raise ValueError(f"{earlier} is not a report of causes.")
        causes, dropped = carry_confirmations(causes, confirmed)
        if dropped:
            notes.append(f"{dropped} confirmed cause{'s have' if dropped != 1 else ' has'} other cases now. A person must confirm {'them' if dropped != 1 else 'it'} again.")

    say("4 of 5: ranking the options")
    ranking = rounds(lambda: rank(analysis, criteria, today=today, options=options, prices=prices, causes=causes, **settings,
                                  reader=ai(RankingReader, setup=get_field(field))))

    say("5 of 5: writing the page")
    questions = open_questions(analysis, Verifier(data, policy, findings=findings), priced=prices or ())
    notes += missing_answers(analysis, criteria)
    files = {"causes.json": _json(causes), "ranking.json": _json(ranking), **({"value.json": _json(worth)} if worth else {})}
    proposal = _proposal(analysis, criteria, ranking, verify_bundle(bundle), files)
    pages = Pages(analysis, data, criteria, ranking, worth, causes, questions, state={
        "no_value": no_value, "price_sheet": price_sheet, "notes": notes, "folder": TO_REVIEW, "bundle": bundle.name,
        "criteria_sha256": criteria_sha256(criteria), "proposal": proposal["decision_id"]})
    to_review = {"open_checks.csv": sheet(questions, findings or Findings(), data), "causes.json": files["causes.json"],
                 **({"prices.json": _json(price_sheet)} if price_sheet else {})}
    folder = _publish(output_dir, files, pages, to_review, {
        "bundle": bundle.name, "run_id": ranking["run_id"], "criteria_sha256": criteria_sha256(criteria), "today": today,
        "findings_sha256": findings.sha256 if findings else None,
        "price_sheet_sha256": sha256(_json(price_sheet)).hexdigest() if prices else None})
    proposal["recommendation"] = {"path": str(folder.resolve()), "sha256": sha256((folder / "manifest.json").read_bytes()).hexdigest()}
    return folder, (store or DecisionStore()).save(proposal), ranking


def missing_answers(analysis, criteria) -> list[str]:
    """What the company can answer once to settle many enquiries, and what its answer on mistyped numbers did, as notes for its page."""
    notes, setup = [], get_field(criteria.field)
    item, unit = setup.item, setup.unit
    if criteria.limits.eta_failed_after_hours is None and (waiting := wrong_times_without_a_limit(analysis)):
        notes.append(f"In {waiting} enquiries the last reply gives a wrong arrival time, and nothing else keeps it open. One answer of the company "
                     "can settle them: from how many hours on does such a reply count as failed? (eta_failed_after_hours in the criteria document)")
    waiting, words = unexplained_case_words(analysis)
    if waiting:
        asked = {"passed_on": "Which of these words mean that a case was passed on to the team that solves it",
                 "ending": "Was the request settled when a case ended with these words"}
        notes.append(f"In {waiting} enquiries the case records use words that only the company can explain. "
                     + " ".join(f"{asked[kind]}: {', '.join(found)}?" for kind, found in words.items())
                     + " (cases in the criteria document)")
    if waiting := repeats_after_news(analysis):
        notes.append(f"In {waiting} enquiries the customer asked for the same thing again after the {item} had news. One answer of the company settles "
                     "them: does this count as asking again? (repeat_counts_after_news in the criteria document)")
    if criteria.mistyped_numbers is None and (waiting := mistyped_numbers(analysis)):
        notes.append(f"In {waiting} enquiries the customer's number names none of their {item}s, and is one typing mistake away from exactly one of them. "
                     "One answer of the company can settle them: may we read it as that one? (mistyped_numbers in the criteria document)")
    if read := numbers_read_as_mistyped(analysis):
        notes.append(f"In {len(read)} enquiries the customer's number was read as the {item} that is one typing mistake away, as the company allows: "
                     + ", ".join(read[:5]) + (f" and {len(read) - 5} more" if len(read) > 5 else "") + ".")
    if criteria.status_if_units_differ is None and (waiting := units_that_differ(analysis)):
        notes.append(f"In {waiting} enquiries the {unit}s of a {item} were in different states when the reply was sent. One answer of the company can settle "
                     f"them: is the status of the {item} that of the newest event, or of the {unit} furthest behind? (status_if_units_differ in the criteria document)")
    if waiting := units_then_the_whole(analysis):
        notes.append(f"In {waiting} enquiries the customer asked about one {unit} and then the same about the whole {item}. One answer of the company settles "
                     "them: does this count as asking again? (unit_then_whole_is_repeat in the criteria document)")
    if possible := analysis["data_readiness"].get("possible_follow_ups"):
        ids = ", ".join(row["enquiry_id"] for row in possible[:5]) + (f" and {len(possible) - 5} more" if len(possible) > 5 else "")
        notes.append(f"{len(possible)} contacts have no group and may follow up on an earlier enquiry of the same customer: {ids}. No record links "
                     "them, so the ranges include both cases. A corrected reference in the CRM settles it.")
    return notes


# ---------------------------------------------------------------- the folder


def _publish(output_dir, files, pages, to_review, facts):
    """Write the folder in one step. An existing one is kept, with the edits of people in it."""
    with TemporaryDirectory(dir=output_dir, prefix=".staging-") as temporary:
        staged, artifacts = Path(temporary) / "recommendation", {}
        (staged / "records").mkdir(parents=True)
        (staged / TO_REVIEW).mkdir()

        def write(name, content):
            (staged / name).write_bytes(content)
            artifacts[name] = sha256(content).hexdigest()

        for name, content in files.items():
            write(name, content)
        write("index.html", pages.index())
        write("enquiries.html", pages.enquiries())
        for name, content in pages.records():
            write(name, content)
        for name, content in to_review.items():
            (staged / TO_REVIEW / name).write_bytes(content)
        manifest = _json({"schema_version": SCHEMA_VERSION, **facts, "artifacts": dict(sorted(artifacts.items()))})
        (staged / "manifest.json").write_bytes(manifest)
        folder = Path(output_dir) / f"recommendation-{sha256(manifest).hexdigest()[:24]}"
        if folder.exists():
            verify_recommendation(folder)
        else:
            shutil.move(staged, folder)
    return folder


def verify_recommendation(path) -> str:
    """The fingerprint of a folder whose results are unchanged. The files in ``to_review`` may change."""
    root = Path(path)
    manifest = (root / "manifest.json").read_bytes()
    artifacts = json.loads(manifest)["artifacts"]
    found = {file.relative_to(root).as_posix() for file in root.rglob("*") if file.is_file()}
    if {name for name in found if not name.startswith(f"{TO_REVIEW}/")} != {*artifacts, "manifest.json"}:
        raise ValueError(f"The files of {root.name} differ from its manifest.")
    for name, expected in artifacts.items():
        if sha256((root / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"{root.name}/{name} was changed after it was written.")
    return sha256(manifest).hexdigest()


# ---------------------------------------------------------------- the proposal in the store of decisions


def _proposal(analysis, criteria, ranking, bundle, files):
    """The draft that the company decides on, bound to exactly these results."""
    names = list(ranking["table"]) or [ranking["today"]]
    bindings = {"kind": "ranking", "bundle": {"run_id": bundle["run_id"], "bundle_sha256": bundle["bundle_sha256"]},
                "today": ranking["today"], "options": names, "criteria_sha256": criteria_sha256(criteria),
                "results": {name: sha256(content).hexdigest() for name, content in files.items()}}
    inputs = {name: entry["sha256"] for name, entry in analysis["run_provenance"]["input_files"].items()}
    return {
        "schema_version": SCHEMA_VERSION, "kind": "ranking", "decision_id": canonical_hash(bindings), "bindings": bindings,
        "lineage_key": canonical_hash({"kind": "ranking", "company": criteria.company, "today": ranking["today"], "options": names, "inputs": inputs}),
        "suggested_action": ranking["next_step"], "title": STEPS.get(ranking["next_step"], "A person decides"),
        "reason": " ".join([STATUS[ranking["status"]] + ".", *ranking["why"]]), "first": ranking["first"], "options": names,
        "proposed_options": [ranking["first"]] if ranking["first"] else (ranking["retest"] or {}).get("options", []),
        "over_a_limit": sorted(ranking["over_a_limit"]), "evidence_label": "illustrative" if ranking["dataset_origin"] == "synthetic"
        or ranking["prices"] == "illustrative" else "company",
        "bundle_path": bundle["path"], "bundle_artifacts": bundle["artifacts"], "authorizes_deployment_change": False,
    }


def as_text(folder, saved, ranking, summary):
    """What the command prints."""
    return "\n".join([summary, "", f"Page: {folder / 'index.html'}", f"Still to settle by people: {folder / TO_REVIEW}",
                      f"Proposal {saved['decision_id']} is in the store of decisions ({saved['approval_state'].replace('_', ' ')}). "
                      "Record the decision with: python -m evaluator.decisions choose"])


def progress(text):
    print(text, file=sys.stderr, flush=True)
