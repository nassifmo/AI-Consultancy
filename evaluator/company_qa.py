"""Compare a company's approved QA labels with the evaluator's independent verdicts.

The company's measure is the reference for its own rubric. The evaluator's result is shown
alongside it, and rows are paired only when the same reply, criterion, rubric definition and
time basis match. Disagreements are listed with the source references needed to investigate them.

Inputs (both through reviewed intake):

* ``company_qa.csv`` with ``review_id, response_id, enquiry_id, criterion_key, rubric_version, label``
  and optional ``reviewed_at, scope_ref, source_ref``.
* ``export_metadata.json -> company_qa_mapping``, the approved criterion mapping::

      {"approved_by": "...", "approved_at": "...", "source_ref": "...",
       "criteria": {"<criterion_key>": {"evaluator_criterion": "eta_accuracy",
                                         "rubric_version": "QA-1", "time_basis": "first_reply",
                                         "labels": {"Pass": "pass", "Fail": "fail"}}},
       "aggregates": [...]}

Reviewer identities and comments are never copied into the output, and QA data is never sent to a
language model provider.
"""

from collections import Counter, defaultdict

from .exports import reference


CANONICAL_FIELDS = ("review_id", "response_id", "enquiry_id", "criterion_key", "rubric_version", "label",
                    "reviewed_at", "scope_ref", "source_ref")
LABELS = {"pass", "fail", "unknown", "not_applicable"}
TIME_BASES = {"first_reply": "initial_reply", "final_reply": "last_reply"}
FINAL_REPLY_CRITERION = "final_reply_accuracy"


def _mapping(metadata):
    mapping = metadata.get("company_qa_mapping")
    if not isinstance(mapping, dict):
        return None, "No approved criterion mapping was supplied."
    if not isinstance(mapping.get("approved_by"), str) or not mapping["approved_by"].strip():
        return None, "The criterion mapping has no recorded approval."
    criteria = mapping.get("criteria")
    if not isinstance(criteria, dict) or not criteria:
        return None, "The criterion mapping lists no criteria."
    clean = {}
    for key, spec in criteria.items():
        if (not isinstance(spec, dict) or not isinstance(spec.get("evaluator_criterion"), str)
                or not isinstance(spec.get("rubric_version"), str)
                or spec.get("time_basis", "first_reply") not in TIME_BASES
                or not isinstance(spec.get("labels"), dict)
                or any(value not in LABELS for value in spec["labels"].values())):
            continue
        clean[key] = {**spec, "time_basis": spec.get("time_basis", "first_reply")}
    if not clean:
        return None, "No criterion mapping entry is valid."
    return {**mapping, "criteria": clean}, None


def _evaluator_label(grade):
    status = (grade or {}).get("status")
    if status == "met":
        return "pass"
    if status in {"unmet", "partial"}:
        return "fail"
    if status == "measured":
        return "fail" if grade.get("severity") in {"material", "critical"} else "pass"
    if status == "not_applicable":
        return "not_applicable"
    return "unknown"


def _judged_response(data, responses, summary):
    """The response row the evaluator judged for a time basis, or None if not uniquely identifiable."""
    if not summary or not summary.get("sent_at"):
        return None
    at = data.time("responses", summary["sent_at"])
    matches = [row for row in responses
               if data.time("responses", row.get("sent_at")) == at and row.get("actor_type") == summary.get("actor_type")
               and row.get("purpose") in {"answer", "correction", "case_update"}]
    return matches[0] if len(matches) == 1 else None


_SCOPES = {"first_reply": {"initial", "initial_and_final"}, "final_reply": {"final", "initial_and_final"}}


def _judged_by_id(responses, verification, basis):
    """The reply the evaluator judged, identified by response ID from its per-reply findings."""
    ids = [item.get("response_id") for item in verification.get("replies") or ()
           if item.get("scope") in _SCOPES[basis] and item.get("response_id") in responses]
    return responses[ids[0]] if len(ids) == 1 else None


def compare_company_qa(data, results):
    """Return the QA comparison, or a not-supplied record when no labels are present."""
    rows = data.tables.get("company_qa") or []
    conflicts = data.conflicts.get("company_qa") or []
    file_status = data.files.get("company_qa.csv", {}).get("status", "missing")
    if not rows and not conflicts:
        return {"status": "not_supplied" if file_status in {"missing", "not_supplied"} else "unreadable",
                "reason": "No company QA labels were supplied. The evaluation runs normally without them."}
    mapping, mapping_problem = _mapping(data.metadata)
    responses = {row["response_id"]: row for row in data.tables.get("responses", ())}
    by_enquiry_responses = defaultdict(list)
    for row in data.tables.get("responses", ()):
        by_enquiry_responses[row["enquiry_id"]].append(row)
    results = {result["enquiry_id"]: result for result in results}

    pairs, incompatible, unmatched, rejected = [], [], [], []
    keyed = defaultdict(list)
    for row in rows:
        clean = {field: row.get(field) or None for field in CANONICAL_FIELDS}
        clean["source"] = reference_row(row)
        if mapping is None:
            incompatible.append({**clean, "reason": mapping_problem})
            continue
        spec = mapping["criteria"].get(row.get("criterion_key"))
        if spec is None:
            incompatible.append({**clean, "reason": "The company criterion has no approved mapping."})
            continue
        if row.get("rubric_version") != spec["rubric_version"]:
            incompatible.append({**clean, "reason": f"Rubric version {row.get('rubric_version')!r} differs from the "
                                                    f"mapped definition {spec['rubric_version']!r}."})
            continue
        company_label = spec["labels"].get(row.get("label"))
        if company_label is None:
            incompatible.append({**clean, "reason": "The company label has no approved mapping."})
            continue
        response = responses.get(row.get("response_id"))
        if response is None:
            rejected.append({**clean, "reason": "The response ID is not in the approved exports."})
            continue
        if response.get("enquiry_id") != row.get("enquiry_id"):
            rejected.append({**clean, "reason": "The response belongs to a different enquiry than recorded."})
            continue
        clean["company_label"] = company_label
        keyed[(row["response_id"], spec["evaluator_criterion"], spec["rubric_version"], spec["time_basis"])].append(
            (clean, spec))

    conflicting = []
    for key, entries in keyed.items():
        labels = {clean["company_label"] for clean, _ in entries}
        if len(labels) > 1:
            conflicting.extend({**clean, "reason": "Conflicting company ratings for the same reply, criterion "
                                                   "and rubric. Reconcile before pairing."} for clean, _ in entries)
            continue
        clean, spec = entries[0]
        duplicates = len(entries) - 1
        response_id, criterion, rubric, basis = key
        result = results.get(clean["enquiry_id"])
        verification = (result or {}).get("verification") or {}
        judged = _judged_by_id(responses, verification, basis) or _judged_response(
            data, by_enquiry_responses[clean["enquiry_id"]], verification.get(TIME_BASES[basis]))
        if result is None or judged is None or judged["response_id"] != response_id:
            unmatched.append({**clean, "reason": f"The evaluator did not judge this reply as the {basis.replace('_', ' ')}."})
            continue
        if criterion == FINAL_REPLY_CRITERION:
            match = (verification.get("last_reply") or {}).get("matches_record")
            grade = {"status": "met" if match is True else "unmet" if match is False else "unknown",
                     "refs": (verification.get("last_reply") or {}).get("refs", [])}
        else:
            grade = (result.get("criteria") or {}).get(criterion)
            if grade is None:
                unmatched.append({**clean, "reason": f"The evaluator did not grade {criterion} for this enquiry."})
                continue
        evaluator_label = _evaluator_label(grade)
        company = clean["company_label"]
        if "unknown" in {company, evaluator_label}:
            category = "unknown"
        elif company == evaluator_label:
            category = "agreement"
        elif company == "pass" and evaluator_label == "fail":
            category = "company_pass_evaluator_fail"
        elif company == "fail" and evaluator_label == "pass":
            category = "company_fail_evaluator_pass"
        else:
            category = "applicability_disagreement"
        pairs.append({**clean, "evaluator_criterion": criterion, "time_basis": basis,
                      "evaluator_label": evaluator_label, "category": category,
                      "duplicate_copies": duplicates,
                      "evaluator_reason": grade.get("reason"), "evaluator_refs": grade.get("refs", []),
                      "response_ref": reference("responses", judged)})

    in_scope = [result for result in results.values() if result.get("in_scope")]
    paired_enquiries = {pair["enquiry_id"] for pair in pairs}
    counts = Counter(pair["category"] for pair in pairs)
    assessable = counts["agreement"] + counts["company_pass_evaluator_fail"] + counts["company_fail_evaluator_pass"] \
        + counts["applicability_disagreement"]
    return {
        "status": "compared" if pairs else "no_comparable_pairs",
        "reference": "The company's approved QA measure is the reference for its own rubric. The evaluator's "
                     "independent result is shown alongside it. Neither label is changed.",
        "mapping": {key: dict(spec) for key, spec in (mapping or {}).get("criteria", {}).items()},
        "mapping_problem": mapping_problem,
        "counts": {
            "rows": len(rows) + len(conflicts), "paired": len(pairs), "agreement": counts["agreement"],
            "company_pass_evaluator_fail": counts["company_pass_evaluator_fail"],
            "company_fail_evaluator_pass": counts["company_fail_evaluator_pass"],
            "applicability_disagreement": counts["applicability_disagreement"],
            "unknown": counts["unknown"], "unmatched": len(unmatched), "incompatible": len(incompatible),
            "rejected": len(rejected), "conflicting": len(conflicting) + len(conflicts),
        },
        "paired_agreement_rate": counts["agreement"] / assessable if assessable else None,
        "sample_coverage": {
            "labelled_enquiries": len(paired_enquiries), "in_scope_enquiries": len(in_scope),
            "fraction": len(paired_enquiries) / len(in_scope) if in_scope else None,
            "note": "Company QA is a sample. Agreement describes the labelled replies only.",
        },
        "pairs": pairs,
        "disagreements": [pair for pair in pairs if pair["category"] not in {"agreement"}],
        "unmatched": unmatched, "incompatible": incompatible, "rejected": rejected,
        "conflicting": conflicting + [{"source": reference_row(row), "reason": "Conflicting export rows for one review ID."}
                                      for row in conflicts],
        "aggregates": (mapping or {}).get("aggregates") or data.metadata.get("company_qa_aggregates"),
        "aggregate_note": "Company aggregates without case labels are context only; paired disagreement is unavailable for them.",
    }


def reference_row(row):
    return f"company_qa.csv#{row.get('review_id')}"


def qa_csv_rows(comparison):
    """Rows for the downloadable QA register, without reviewer identities or comments."""
    rows = []
    for group in ("pairs", "unmatched", "incompatible", "rejected", "conflicting"):
        for item in comparison.get(group, []) or []:
            rows.append({"group": group, **{key: value for key, value in item.items()
                                            if key not in {"reviewer", "reviewer_id", "comment", "comments"}}})
    return rows
