"""Grade support exports or a single normalized enquiry."""

import argparse
import json
from pathlib import Path
import sys

from fields import get_field

from .claim_reader import OllamaClaimReader
from .openrouter import Stopped
from .grading import grade_enquiry
from .verification import verify_exports


def _declared_field(exports):
    """The field an export names. The loader checks the file itself later."""
    path = Path(exports) / "export_metadata.json" if exports is not None else None
    if path is None or not path.is_file():
        return get_field()
    metadata = json.loads(path.read_text(encoding="utf-8-sig"))
    return get_field(metadata.get("field") if isinstance(metadata, dict) else None)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("enquiry", nargs="?", help="Path to a normalized enquiry JSON file, or - for standard input.")
    parser.add_argument("--exports", type=Path, help="Path to an exports directory.")
    parser.add_argument("--policy", type=Path, default=Path(__file__).with_name("policy.json"))
    parser.add_argument("--criteria", type=Path,
                        help="Company criteria document (YAML). Its limits replace those in the policy.")
    parser.add_argument("--analyze", action="store_true", help="Compare assigned groups and calculate costs.")
    parser.add_argument("--conversations", action="store_true",
                        help="Report what whole conversations (messages.csv) show, read by a local model.")
    parser.add_argument("--analysis-config", type=Path, help="Optional JSON analysis settings.")
    parser.add_argument("--output-dir", type=Path, help="Parent directory for the immutable analysis bundle.")
    parser.add_argument("--ollama-model", metavar="MODEL", help="Use an installed local model to read questions and replies.")
    parser.add_argument("--max-claim-reads", type=int, help="Limit the questions to the AI (default: 25). One reply needs about ten.")
    advice = parser.add_argument_group("recommendation (--recommend, needs --exports, --criteria, --today and --output-dir)")
    advice.add_argument("--recommend", action="store_true",
                        help="Run every step to a ranked proposal on one page. With --ollama-model the AI reads prices, causes and "
                             "priorities, and with --max-claim-reads the replies too.")
    advice.add_argument("--today", help="The group that shows today's workflow. Not needed if the files name no groups.")
    advice.add_argument("--option", action="append", help="A tested alternative. Default: every other group.")
    advice.add_argument("--reviewed", type=Path, metavar="FOLDER",
                        help="The to_review folder of an earlier run, with the answers, confirmations and prices of people.")
    advice.add_argument("--prices", type=Path, help="A price sheet that Finance approved, instead of the one in the reviewed folder.")
    advice.add_argument("--staff-price-confirmed", metavar="WHO, WHERE",
                        help="Finance's confirmation, when the export holds another staff rate than the approved price.")
    advice.add_argument("--finance-inputs", type=Path, help="Finance inputs JSON with posted credits, refunds and claims.")
    advice.add_argument("--store", type=Path, default=Path("decisions"), help="The store of decisions (default: decisions).")
    advice.add_argument("--hosted-model", metavar="MODEL",
                        help="Let a hosted model read instead of a local one, through OpenRouter (for example anthropic/claude-sonnet-5.6). "
                             "Only for our synthetic data with an example criteria document. The key comes from OPENROUTER_API_KEY. It costs money.")
    advice.add_argument("--spend-up-to", metavar="USD", help="The most that the hosted model may cost, in dollars. Needed with --hosted-model.")
    hosted = parser.add_argument_group("hosted reply reader (synthetic benchmarks only, billable)")
    hosted.add_argument("--claim-provider", choices=["openai", "anthropic"],
                        help="Read questions and replies with a hosted model. Keys come from OPENAI_API_KEY or ANTHROPIC_API_KEY.")
    hosted.add_argument("--claim-model", help="Hosted model ID (default: gpt-6-luna or claude-haiku-5-5). No substitution.")
    hosted.add_argument("--allow-billable-claim-reads", action="store_true", help="Required opt-in for hosted reads.")
    hosted.add_argument("--claim-max-output-tokens", type=int, help="Output token cap per hosted call (default: 1000).")
    hosted.add_argument("--claim-max-usd", type=str, help="Estimated local spend stop in USD (default: 0.50).")
    hosted.add_argument("--claim-rate-card", type=Path, help="Reviewed JSON rate card replacing the bundled dated estimates.")
    hosted.add_argument("--claim-preflight", action="store_true",
                        help="Validate the reviewed synthetic export and limits without a key or network use.")
    options = parser.parse_args()
    if (options.enquiry is None) == (options.exports is None):
        parser.error("Supply either a normalized enquiry or --exports.")
    if options.analyze and options.exports is None:
        parser.error("--analyze requires --exports.")
    for name in ("today", "option", "reviewed", "prices", "staff_price_confirmed", "finance_inputs", "hosted_model", "spend_up_to"):
        if getattr(options, name) is not None and not options.recommend:
            parser.error(f"--{name.replace('_', '-')} requires --recommend.")
    if options.recommend:
        if None in (options.exports, options.criteria, options.output_dir):
            parser.error("--recommend requires --exports, --criteria and --output-dir, and --today if the files name groups.")
        if options.analyze or options.conversations or options.claim_provider:
            parser.error("--recommend runs alone, with a local model (--ollama-model) or a hosted one (--hosted-model).")
        if (options.hosted_model is None) != (options.spend_up_to is None):
            parser.error("--hosted-model and --spend-up-to go together: nothing is asked without a limit.")
        if options.hosted_model and (options.ollama_model or options.max_claim_reads):
            parser.error("Choose either --ollama-model or --hosted-model. The limit of a hosted model is --spend-up-to.")
    elif options.conversations:
        if options.exports is None or options.ollama_model is None or options.output_dir is None:
            parser.error("--conversations requires --exports, --ollama-model and --output-dir.")
        if options.analyze or options.criteria or options.analysis_config or options.claim_provider:
            parser.error("--conversations runs alone, with a local model only.")
    elif not options.analyze and (options.analysis_config is not None or options.output_dir is not None):
        parser.error("--analysis-config and --output-dir require --analyze.")
    if options.ollama_model is not None and options.exports is None:
        parser.error("--ollama-model requires --exports.")
    hosted_options = [options.claim_model, options.claim_max_output_tokens, options.claim_max_usd,
                      options.claim_rate_card]
    if options.claim_provider is None and (any(value is not None for value in hosted_options)
                                           or options.allow_billable_claim_reads or options.claim_preflight):
        parser.error("Hosted reader options require --claim-provider.")
    if options.claim_provider is not None and options.ollama_model is not None:
        parser.error("Choose either --ollama-model or --claim-provider.")
    if options.claim_provider is not None and options.exports is None:
        parser.error("--claim-provider requires --exports.")
    if options.max_claim_reads is not None and options.ollama_model is None and options.claim_provider is None:
        parser.error("--max-claim-reads requires --ollama-model or --claim-provider.")
    try:
        if options.recommend:
            from .decision_store import DecisionStore
            from .ranking import as_text as ranking_text
            from .recommend import as_text, progress, recommend

            def read(path):
                return json.loads(path.read_text(encoding="utf-8-sig")) if path else None

            hosted = None
            if options.hosted_model:
                from .openrouter import OpenRouter, find_model

                hosted = OpenRouter(find_model(options.hosted_model), limit_usd=options.spend_up_to, say=progress,
                                    answers=options.output_dir / "hosted_answers.jsonl")
                progress(f"{hosted.check_key():.2f} dollars are left on the key")
            folder, saved, ranking = recommend(
                options.exports, options.criteria, today=options.today, output_dir=options.output_dir, base_policy=read(options.policy),
                options=options.option, prices_path=options.prices, staff_price_confirmed=options.staff_price_confirmed,
                finance_inputs=read(options.finance_inputs), reviewed=options.reviewed, model=options.ollama_model,
                reply_reads=options.max_claim_reads, config=read(options.analysis_config), store=DecisionStore(options.store), say=progress, hosted=hosted)
            if hosted is not None:
                progress(hosted.spending())
            print(as_text(folder, saved, ranking, ranking_text(ranking)))
            return 0
        if options.conversations:
            from .conversation_results import run_conversations

            result, path = run_conversations(options.exports, options.output_dir, options.ollama_model,
                                             max_reads=options.max_claim_reads)
            print(path, file=sys.stderr)
            print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
            return 0
        setup = _declared_field(options.exports)
        reader = None
        if options.ollama_model is not None:
            limit = 25 if options.max_claim_reads is None else options.max_claim_reads
            reader = OllamaClaimReader(options.ollama_model, max_reads=limit, setup=setup)
            if problem := reader.check_ready():
                raise ValueError(f"The local AI reader cannot run. {problem}")
        elif options.claim_provider is not None:
            from .hosted_readers import hosted_reader_for_exports, load_rate_card, preflight

            settings = {
                "model": options.claim_model, "allow_billable": options.allow_billable_claim_reads,
                "max_reads": options.max_claim_reads, "max_output_tokens": options.claim_max_output_tokens,
                "max_usd": options.claim_max_usd, "rate_card": load_rate_card(options.claim_rate_card),
            }
            if options.claim_preflight:
                print(json.dumps(preflight(options.exports, options.claim_provider, **settings), indent=2))
                return 0
            reader = hosted_reader_for_exports(options.exports, options.claim_provider, **settings)
        policy = json.loads(options.policy.read_text(encoding="utf-8-sig"))
        if options.criteria is not None:
            from .company_criteria import load_criteria, policy_for

            criteria = load_criteria(options.criteria)
            if criteria.field != setup.name:
                raise ValueError(f"The criteria document is for {criteria.field}, but the export is for {setup.name}.")
            policy = policy_for(criteria, policy)
        intake_audit = None
        if options.exports is not None:
            from pilot.approval import audit_for_evaluation

            intake_audit = audit_for_evaluation(options.exports)
        if options.analyze:
            from .analysis import analyze_exports

            config = (json.loads(options.analysis_config.read_text(encoding="utf-8-sig"))
                      if options.analysis_config else None)
            result = analyze_exports(options.exports, policy, config, claim_reader=reader, intake_audit=intake_audit)
            if options.output_dir:
                from .reporting import write_run_bundle

                path = write_run_bundle(options.output_dir, result, policy)
                print(path, file=sys.stderr)
        elif options.exports is not None:
            result = verify_exports(options.exports, policy, claim_reader=reader)
            if intake_audit is not None:
                result["intake_source_audit"] = intake_audit
        else:
            source = sys.stdin.read() if options.enquiry == "-" else Path(options.enquiry).read_text(encoding="utf-8-sig")
            result = grade_enquiry(policy, json.loads(source.lstrip("\ufeff")))
    except (OSError, ValueError, TypeError, OverflowError, ArithmeticError, Stopped) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
