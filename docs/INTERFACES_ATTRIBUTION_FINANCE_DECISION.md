# Interfaces: attribution, financial assessment and decision review

Working contract between Component 4 (comparison and attribution), Component 5 (financial
assessment) and Component 6 (recommendations and review). Each component may add fields; it must
not rename or remove these. Monetary values are decimal strings; durations are integer seconds
or microseconds as stated. All IDs are content hashes (SHA-256, first 24 hex characters) of the
canonical JSON of their binding inputs.

## 1. Comparison record (Component 4 → 5, 6, Streamlit)

`analysis["comparison_records"]` is a list; `evaluator.attribution.get_comparison(analysis,
comparator, candidate, experiment_id=None)` returns one record or `None`.

```json
{
  "schema_version": "comparison-1.0",
  "comparison_id": "<hash of experiment_id, comparator, candidate, scope, checkpoint>",
  "experiment_id": "EXP-1 | null (no manifest: legacy dataset-wide design)",
  "comparator": "human_baseline", "candidate": "agent_v2",
  "scope": {"population": "...", "enrolment_window": ["iso", "iso"], "checkpoint_days": 7,
            "unit": "enquiry"},
  "validation": {"status": "decision_grade | descriptive | blocked",
                 "design_valid": true, "reasons": [{"code": "...", "detail": "..."}]},
  "allocation": {"blocks": [{"block": "B1", "planned": {"arm": "0.5"}, "observed": {"arm": 10},
                             "expected": {"arm": 10.0}, "test": "exact_binomial | pearson | insufficient",
                             "p_value": 0.4, "adjusted_threshold": 0.001, "flagged": false}],
                 "roster_complete": true},
  "counts": {"assigned": {"arm": 0}, "eligible": {"arm": 0}, "excluded": {"reason": 0},
             "crossovers": 0},
  "handling_breakdown": {"arm": {"actual_config": {"cfg": 0}, "handoffs": 0, "overrides": 0}},
  "metrics": {"<metric key>": {
      "verified_rate": {"arm": 0.0}, "assessable_rate": {"arm": 0.0},
      "unknown_range": {"arm": [0.0, 0.0]},
      "difference": {"point": 0.0, "unknown_range": [0.0, 0.0],
                     "interval": {"statistic": "...", "lower": 0.0, "upper": 0.0, "confidence": 0.95,
                                  "method": "customer_cluster_bootstrap", "seed": 0, "valid_resamples": 0}
                                 | null,
                     "precision_status": "estimated | too_few_units | insufficient_variation"},
      "coverage_gap": {"difference": 0.0, "limit": 0.05, "flagged": false},
      "known_difference": {"point": 0.0, "interval": null, "assumption": "...",
                           "tipping_point": {"arm": "agent_v2", "known_rate": 0.89, "unknown": 62, "rate_needed": 0.86,
                                             "status": "can_disappear | cannot_disappear | nothing_unknown | no_difference"}},
      "conclusion": "holds_in_every_case | estimated | needs_judgement | not_settled | null"}},
  "coverage_warnings": [{"code": "coverage_gap | unknown_outcomes_above_limit", "detail": "..."}],
  "safety": {"confidence": 0.95, "sided": "one", "method": "exact_binomial_upper",
             "status": "assessed | gap",
             "arms": {"arm": {"critical_failures": 0, "unknown": 0, "n": 0, "upper_bound": 0.0,
                              "min_service_lower_bound": 0.0}}},
  "refs": ["experiment_manifest.json#EXP-1", "allocations.csv#A1"]
}
```

`known_difference` exists for rates only. `coverage_warnings` appear when the shares that could be checked lie more than
`coverage_gap_limit` apart, or when more than `unknown_outcome_limit` of the outcomes of one arm are unknown (both are
analysis settings). They keep the decision gate `evidence_coverage` open unless the conclusion for the selected outcome is
`holds_in_every_case`.

`decision_grade` requires: a manifest-declared concurrent fixed-probability enquiry-level
randomization, assignment before the first treatment-relevant event, a reconciled roster with no
unexplained allocation flag, and adequate independent units. Everything else is `descriptive`
(still reportable) or `blocked` (an unexplained mismatch). The previous dataset-wide
`data_readiness.comparison_status` stays for compatibility.

## 2. Finance package (Component 5 → 6, Streamlit)

`evaluator.finance_package.build_finance_package(bundle_path, comparison_id, inputs)` returns a
versioned artifact stored beside, not inside, the run bundle; it never changes the run ID.

```json
{
  "schema_version": "finance-1.0",
  "package_id": "<hash of the bindings and inputs>", "revision": 1,
  "bindings": {"run_id": "...", "bundle_sha256": "...", "comparison_id": "...",
               "intake_approval_id": "... | null", "outcome": "verified_resolution",
               "payer": "carrier", "currency": "USD", "horizon": ["YYYY-MM", "YYYY-MM"],
               "ledger_freeze": "iso"},
  "views": {
    "handling": {"status": "complete | partial | modeled", "per_enquiry": {"arm": "0.40"},
                 "delta_per_enquiry": "3.20", "unallocated": "0.00"},
    "downstream": {"status": "reconciled | partial | unknown", "net_per_enquiry": {"arm": "-1.30"},
                   "items": [{"item_id": "...", "root_enquiry_id": "...", "net": "...",
                              "settlement": "settled | pending", "payer": "..."}]},
    "scenario": {"status": "conditional | unavailable", "break_even_per_extra_success": "40.00 | null",
                 "worst_case": "unbounded | <amount>", "sensitivity": []}},
  "capacity": {"active_hours_released_per_1000": "50"},
  "financial_effect": {"status": "supported | unsupported", "reasons": []},
  "evidence_status": "illustrative | company_reviewed",
  "review": {"state": "draft | reviewed", "reviewer": null, "evidence_refs": []}
}
```

Downstream input (`inputs["downstream"]`, also the JSON uploaded in the app):

```json
{"scope": "included",
 "buckets": [{"bucket_id": "CLAIMS", "linkage_ref": "...", "verified_empty_ref": "... (optional)"}],
 "required_buckets": ["CLAIMS"],
 "records": [{"item_id": "...", "bucket_id": "CLAIMS", "source_document": "...", "source_line": "1",
              "kind": "charge | credit | reversal", "amount": "120.00", "currency": "USD", "payer": "carrier",
              "incurred_at": "iso", "posted_at": "iso", "settlement": "settled | pending",
              "root_enquiry_id": "... (or allocations: [{root_enquiry_id, amount}])", "reverses": "item_id"}]}
```

`views.scenario.assumption_sensitivity` lists the break-even threshold under the point estimate, the
sampling interval limits and the unknown-outcome limits of the valued metric.

## 3. Decision and review (Component 6 → Streamlit)

`evaluator.decisions.assess_decision(analysis, comparison_record, finance_package, requirements)`
returns `{decision_id, suggested_action, gates: [{gate, status: passed|open|failed, detail,
resolve_with}], ...}`. `decision_id` hashes the run bundle hashes, pair, outcome, scope, service
and safety settings, finance package ID and proposed action. Actions:
`collect_evidence | incident_review | targeted_retest | continue_controlled_trial |
retain_comparator | propose_monitored_expansion`. Review state:
`draft | awaiting_review | approved | rejected | superseded`, stored in a local, git-ignored,
append-only decision store (`decisions/`). Nothing here changes a deployment.
