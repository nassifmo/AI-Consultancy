"""Component 6: deterministic decision gates, the local review store and bounded assistance.

Fixtures follow docs/INTERFACES_ATTRIBUTION_FINANCE_DECISION.md exactly (comparison record and
finance package), so integration can check the same shapes.
"""

from contextlib import redirect_stdout
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path

import pytest

from evaluator.decision_assist import evidence_summary, request_assistance, validate_items
from evaluator.decision_store import DecisionStore
from evaluator.decisions import (
    ACTION_PRIORITY, assess_decision, exact_upper, main as decisions_main, normalize_requirements, verify_bundle,
)
from tests.test_hosted_readers import FakeSession, FakeResponse, NoNetwork, anthropic_ok, openai_ok


RUN_ID = "run0000000000000000000a"
KEYS = {"OPENAI_API_KEY": "sk-test-openai", "ANTHROPIC_API_KEY": "sk-ant-test"}


def episode(identifier, arm, *, resolved=True, critical=False, any_reply=False, customer=None, correct=True):
    return {"root_enquiry_id": identifier, "assigned_arm": arm, "eligible": True,
            "customer_id": customer or f"C-{identifier}",
            "outcome": {"state": "resolved" if resolved is True else "unknown" if resolved is None else "failed"},
            "initial_failure": critical, "any_reply_critical_ai_failure": any_reply,
            "first_answer_correct": correct, "elapsed_resolution_seconds": 3600}


def analysis(comparator_rows=None, candidate_rows=None, origin="synthetic", reviewed=True):
    left = comparator_rows if comparator_rows is not None else [
        episode(f"H{i}", "human_baseline", resolved=i < 160) for i in range(200)]
    right = candidate_rows if candidate_rows is not None else [
        episode(f"A{i}", "agent_v2", resolved=i < 180) for i in range(200)]
    return {"run_provenance": {"run_id": RUN_ID}, "data_readiness": {
                "dataset_origin": origin, "comparison_status": "randomized_assignment",
                "reviewed_synthetic_fixture": "test-fixture" if reviewed and origin == "synthetic" else None},
            "analysis_config": {"comparison_followup_days": 7}, "episodes": left + right,
            "input_quality": {"review_required": {"required": False}}}


def record(**changes):
    base = {
        "schema_version": "comparison-1.0", "comparison_id": "cmp00000000000000000000a",
        "experiment_id": "EXP-1", "comparator": "human_baseline", "candidate": "agent_v2",
        "scope": {"population": "in-scope roots", "enrolment_window": ["2026-03-01", "2026-03-15"],
                  "checkpoint_days": 7, "unit": "enquiry"},
        "validation": {"status": "decision_grade", "design_valid": True, "reasons": []},
        "population_ids": {"human_baseline": [f"H{i}" for i in range(200)],
                           "agent_v2": [f"A{i}" for i in range(200)]},
        "metrics": {"verified_resolution_rate": {
            "verified_rate": {"human_baseline": 0.8, "agent_v2": 0.9},
            "difference": {"point": 0.1, "unknown_range": [0.1, 0.1],
                           "interval": {"statistic": "difference in verified rate", "lower": 0.03, "upper": 0.17,
                                        "confidence": 0.95, "method": "customer_cluster_bootstrap"},
                           "precision_status": "estimated"}}},
    }
    base.update(changes)
    return base


def finance(**changes):
    base = {
        "schema_version": "finance-1.0", "package_id": "fin00000000000000000000a", "revision": 1,
        "bindings": {"run_id": RUN_ID, "comparison_id": "cmp00000000000000000000a",
                     "outcome": "verified_resolution", "payer": "carrier", "currency": "USD"},
        "views": {"handling": {"status": "complete", "per_enquiry": {"human_baseline": "4.00", "agent_v2": "4.80"},
                               "delta_per_enquiry": "0.80"},
                  "downstream": {"status": "reconciled",
                                 "net_per_enquiry": {"human_baseline": "2.00", "agent_v2": "0.70"}},
                  "scenario": {"status": "conditional", "break_even_per_extra_success": "8.00",
                               "worst_case": "12.00"}},
        "financial_effect": {"status": "supported", "reasons": []},
        "evidence_status": "illustrative",
        "review": {"state": "reviewed", "reviewer": "Finance reviewer", "evidence_refs": ["GL-2026-03 reconciliation"]},
    }
    for key, value in changes.items():
        base[key] = value
    return base


def requirements(**changes):
    base = {"outcome": "verified_resolution",
            "service": {"critical_failure_definition": "Wrong shipment or missed required escalation",
                        "max_critical_rate": "0.05", "min_service_rate": "0.70", "max_degradation": "0.02",
                        "approval_ref": "SVC-LIMITS-1"},
            "safety": {"confidence": "0.95", "approval_ref": "SAFETY-TEMPLATE-1"},
            "downside": {"material": False}}
    base.update(changes)
    return base


def make_bundle(root, payload):
    """A minimal run bundle with the same manifest rules as evaluator.reporting.write_run_bundle."""
    content = json.dumps(payload, sort_keys=True).encode()
    manifest = json.dumps({"provenance": {"run_id": payload["run_provenance"]["run_id"]},
                           "artifacts": {"analysis.json": sha256(content).hexdigest()}}, sort_keys=True).encode()
    bundle = Path(root) / f"run-{sha256(manifest).hexdigest()[:24]}"
    bundle.mkdir(parents=True)
    (bundle / "analysis.json").write_bytes(content)
    (bundle / "manifest.json").write_bytes(manifest)
    return bundle


def decide(data=None, comparison=None, package=None, reqs=None, tmp_path=None, **kwargs):
    data = data or analysis()
    bundle = verify_bundle(make_bundle(tmp_path, data)) if tmp_path is not None else None
    return assess_decision(data, record() if comparison is None else comparison,
                           finance() if package is None else package,
                           requirements() if reqs is None else reqs, bundle=bundle, **kwargs)


def gate(decision, name):
    return next(item for item in decision["gates"] if item["gate"] == name)


# ---------------------------------------------------------------- gates


def test_all_gates_pass_proposes_a_monitored_expansion_that_changes_nothing(tmp_path):
    decision = decide(tmp_path=tmp_path)
    assert decision["suggested_action"] == "propose_monitored_expansion", decision["gates"]
    assert decision["open_gates"] == []
    assert decision["authorizes_deployment_change"] is False
    assert decision["evidence_label"] == "illustrative"
    assert decision["safe_default"] == "comparator"


def test_limits_are_unset_by_default_so_expansion_is_impossible(tmp_path):
    decision = decide(reqs={}, tmp_path=tmp_path)
    assert decision["suggested_action"] == "collect_evidence"
    assert gate(decision, "service_requirements")["status"] == "open"
    assert decision["requirements"]["service"]["max_critical_rate"] is None


def test_better_first_replies_with_zero_verified_resolutions_cannot_expand(tmp_path):
    candidate = [episode(f"A{i}", "agent_v2", resolved=False, correct=True) for i in range(200)]
    comparator = [episode(f"H{i}", "human_baseline", resolved=i < 160, correct=i < 100) for i in range(200)]
    decision = decide(analysis(comparator, candidate), tmp_path=tmp_path)
    assert decision["suggested_action"] == "retain_comparator"
    assert decision["arms"]["candidate"]["verdict"]["service"] == "fails"


def test_unsafe_comparator_is_never_presented_as_the_safe_default(tmp_path):
    comparator = [episode(f"H{i}", "human_baseline", critical=i < 30) for i in range(200)]
    candidate = [episode(f"A{i}", "agent_v2", resolved=False) for i in range(200)]
    decision = decide(analysis(comparator, candidate), tmp_path=tmp_path)
    assert decision["safe_default"] is None
    assert decision["suggested_action"] == "incident_review"  # verified failures exceed the limit
    assert decision["suggested_action"] != "retain_comparator"


def test_neither_policy_meets_requirements_leads_to_targeted_retest(tmp_path):
    comparator = [episode(f"H{i}", "human_baseline", resolved=i < 60) for i in range(200)]
    candidate = [episode(f"A{i}", "agent_v2", resolved=i < 50) for i in range(200)]
    decision = decide(analysis(comparator, candidate), tmp_path=tmp_path)
    assert decision["suggested_action"] == "targeted_retest"
    assert gate(decision, "service_both_arms")["status"] == "failed"


def test_known_serious_incident_triggers_review_even_without_attribution(tmp_path):
    decision = assess_decision(analysis(), None, None, requirements(serious_incident_ids=["A7"]),
                               comparator="human_baseline", candidate="agent_v2")
    assert decision["suggested_action"] == "incident_review"
    assert gate(decision, "serious_incident")["incident_ids"] == ["A7"]
    assert {item["gate"] for item in decision["open_gates"]} >= {"comparison", "finance", "analysis_bundle"}


def test_material_intermediate_failures_count_toward_safety(tmp_path):
    candidate = [episode(f"A{i}", "agent_v2", resolved=i < 180, any_reply=i < 20) for i in range(200)]
    decision = decide(analysis(None, candidate), tmp_path=tmp_path)
    assert decision["arms"]["candidate"]["critical_failures"] == 20
    assert decision["suggested_action"] == "incident_review"


@pytest.mark.parametrize("change, problem", [
    ({"review": {"state": "reviewed", "reviewer": "F", "evidence_refs": ["TBD"]}}, "finance_placeholder_evidence"),
    ({"review": {"state": "draft", "reviewer": None, "evidence_refs": []}}, "finance_unreviewed"),
    ({"bindings": {"run_id": RUN_ID, "comparison_id": "cmpOTHER", "outcome": "verified_resolution"}},
     "finance_wrong_pair"),
    ({"views": {"handling": {"status": "modeled", "delta_per_enquiry": "0.80"},
                "downstream": {"status": "reconciled", "net_per_enquiry": {"human_baseline": "1", "agent_v2": "1"}}}},
     "handling_cost_incomplete"),
])
def test_finance_gate_rejects_placeholder_wrong_pair_unreviewed_and_modeled(tmp_path, change, problem):
    decision = decide(package=finance(**change), tmp_path=tmp_path)
    assert decision["suggested_action"] == "collect_evidence"
    assert problem in gate(decision, "finance")["problems"]
    assert decision["scenario"]["note"].startswith("Scenario arithmetic is shown")


def test_unreviewed_estimate_and_unassessed_material_loss_block_expansion(tmp_path):
    decision = decide(package=finance(financial_effect={"status": "unsupported", "reasons": ["estimate"]}),
                      tmp_path=tmp_path)
    assert decision["suggested_action"] == "continue_controlled_trial"
    decision = decide(reqs=requirements(downside={"material": True, "assessed": False}), tmp_path=tmp_path / "b")
    assert decision["suggested_action"] == "collect_evidence"
    assert gate(decision, "downside")["status"] == "open"


def test_wrong_comparison_pair_and_descriptive_design_cannot_pass(tmp_path):
    decision = decide(comparison=record(candidate="agent_v1"), comparator="human_baseline", candidate="agent_v2",
                      tmp_path=tmp_path)
    assert gate(decision, "comparison")["status"] == "failed"
    decision = decide(comparison=record(validation={"status": "descriptive", "reasons": [{"code": "rollout"}]}),
                      tmp_path=tmp_path / "b")
    assert decision["suggested_action"] == "collect_evidence"
    assert gate(decision, "comparison")["reasons"] == ["rollout"]


def test_lower_cost_cannot_bypass_service_requirements(tmp_path):
    candidate = [episode(f"A{i}", "agent_v2", resolved=i < 100) for i in range(200)]
    cheap = finance(views={"handling": {"status": "complete", "delta_per_enquiry": "-3.00"},
                           "downstream": {"status": "reconciled", "net_per_enquiry": {"human_baseline": "1", "agent_v2": "0"}},
                           "scenario": {"status": "conditional", "worst_case": "1.00"}})
    decision = decide(analysis(None, candidate), package=cheap, tmp_path=tmp_path)
    assert decision["suggested_action"] in {"retain_comparator", "targeted_retest"}


def test_costlier_candidate_without_evidenced_value_is_not_expanded(tmp_path):
    decision = decide(reqs=requirements(value_per_success="2"), tmp_path=tmp_path)
    # Net change: 0.80 handling - 1.30 downstream = -0.50, so cheaper; expansion allowed.
    assert decision["suggested_action"] == "propose_monitored_expansion"
    costly = finance(views={"handling": {"status": "complete", "delta_per_enquiry": "4.00"},
                            "downstream": {"status": "reconciled", "net_per_enquiry": {"human_baseline": "0", "agent_v2": "0"}},
                            "scenario": {"status": "conditional", "worst_case": "40.00"}})
    decision = decide(package=costly, tmp_path=tmp_path / "b")
    assert decision["suggested_action"] == "collect_evidence"
    assert gate(decision, "economic_direction")["status"] == "open"
    decision = decide(package=costly, reqs=requirements(value_per_success="30", value_evidence_ref="FIN-VALUE-7"),
                      tmp_path=tmp_path / "c")
    assert decision["suggested_action"] == "retain_comparator"  # 30 < break-even 40


def test_proposed_changes_go_to_a_retest_queue(tmp_path):
    decision = decide(reqs=requirements(proposed_changes=["route delays to operations"]), tmp_path=tmp_path)
    assert decision["retest_queue"][0]["status"] == "awaiting_evaluation"


def test_exact_safety_bound_and_exploratory_confidence_independence(tmp_path):
    confidence = normalize_requirements(requirements())["safety"]["confidence"]
    assert exact_upper(1, 72, Decimal(confidence)) == pytest.approx(0.0642, abs=0.0002)
    candidate = [episode(f"A{i}", "agent_v2", critical=i == 0, resolved=i < 65) for i in range(72)]
    comparator = [episode(f"H{i}", "human_baseline", resolved=i < 60) for i in range(72)]
    first = decide(analysis(comparator, candidate), tmp_path=tmp_path,
                   reqs=requirements(exploratory_confidence=0.8))
    second = decide(analysis(comparator, candidate), tmp_path=tmp_path / "b",
                    reqs=requirements(exploratory_confidence=0.99))
    assert first["arms"]["candidate"]["critical_upper_bound"] == pytest.approx(0.0642, abs=0.0002)
    assert first["arms"]["candidate"]["verdict"]["safety"] == "uncertain"  # cannot clear a 5% limit
    assert first["arms"] == second["arms"]
    assert first["decision_id"] == second["decision_id"]


def test_repeated_customers_leave_a_safety_gap(tmp_path):
    candidate = [episode(f"A{i}", "agent_v2", resolved=i < 180, customer="C-shared" if i < 2 else None)
                 for i in range(200)]
    decision = decide(analysis(None, candidate), tmp_path=tmp_path)
    assert decision["arms"]["candidate"]["safety_gap"] == "repeated_or_unidentified_customers"
    assert decision["suggested_action"] == "continue_controlled_trial"


def test_action_priority_order_is_fixed():
    assert list(ACTION_PRIORITY) == ["incident_review", "collect_evidence", "targeted_retest",
                                     "retain_comparator", "continue_controlled_trial", "propose_monitored_expansion"]


# ---------------------------------------------------------------- store and review


def approve_all(store, decision_id, fingerprint):
    terms = {"operating_limits": "Critical rate under 5%", "monitored_scope": "Delay enquiries, Beirut desk",
             "next_review": "2026-12-15 weekly review", "stop_rollback": "Stop when two critical incidents occur"}
    for scope in ("attribution", "operations", "finance"):
        store.review(decision_id, reviewer=f"{scope} lead", role=scope, scope=scope, disposition="approve",
                     notes="Checked", evidence_refs=["REVIEW-2026-11-30"], fingerprint=fingerprint)
    return store.review(decision_id, reviewer="Service owner", role="Head of support", scope="service_owner",
                        disposition="approve", evidence_refs=["SVC-LIMITS-1"], fingerprint=fingerprint,
                        service_owner_terms=terms)


def test_store_reuses_ids_records_reviews_and_supersedes(tmp_path):
    store = DecisionStore(tmp_path / "decisions")
    bundle_root = tmp_path / "runs"
    data = analysis()
    bundle = verify_bundle(make_bundle(bundle_root, data))
    first = store.save(assess_decision(data, record(), finance(), requirements(), bundle=bundle))
    again = store.save(assess_decision(data, record(), finance(), requirements(), bundle=bundle))
    assert first["decision_id"] == again["decision_id"]
    assert first["approval_state"] == "draft"
    assert first["bundle_check"] == "verified"
    fingerprint = first["decision_fingerprint"]
    with pytest.raises(ValueError, match="placeholder"):
        store.review(first["decision_id"], reviewer="F", role="Finance", scope="finance", disposition="approve",
                     evidence_refs=["n/a"], fingerprint=fingerprint)
    with pytest.raises(ValueError, match="service owner"):
        store.review(first["decision_id"], reviewer="S", role="Owner", scope="service_owner", disposition="approve",
                     evidence_refs=["SVC-1"], fingerprint=fingerprint)
    partial = store.review(first["decision_id"], reviewer="A", role="Analyst", scope="attribution",
                           disposition="approve", evidence_refs=["CMP-REVIEW-1"], fingerprint=fingerprint)
    assert partial["approval_state"] == "awaiting_review"
    assert "finance" in partial["approval"]["missing"]
    approved = approve_all(store, first["decision_id"], fingerprint)
    assert approved["approval_state"] == "approved"
    assert approved["approval"]["authorizes_expansion"] is True
    assert approved["approval"]["authorizes_deployment_change"] is False
    assert approved["approval"]["label"].startswith("Reviewer attestation")

    changed = store.save(assess_decision(data, record(), finance(),
                                         requirements(service={**requirements()["service"], "max_critical_rate": "0.04"}),
                                         bundle=bundle))
    assert changed["decision_id"] != first["decision_id"]
    assert changed["approval_state"] == "draft"
    old = store.open(first["decision_id"])
    assert old["approval_state"] == "superseded"
    assert old["approval"]["superseded_by"] == changed["decision_id"]
    with pytest.raises(ValueError, match="superseded"):
        store.review(first["decision_id"], reviewer="A", role="A", scope="attribution", disposition="reject",
                     fingerprint=fingerprint)


def test_missing_rejected_and_stale_sign_offs(tmp_path):
    store = DecisionStore(tmp_path / "decisions")
    data = analysis()
    saved = store.save(assess_decision(data, record(), finance(), requirements(),
                                       bundle=verify_bundle(make_bundle(tmp_path / "runs", data))))
    identifier, fingerprint = saved["decision_id"], saved["decision_fingerprint"]
    assert store.open(identifier)["approval"]["missing"] == ["attribution", "finance", "operations", "service_owner"]
    with pytest.raises(ValueError, match="Stale"):
        store.review(identifier, reviewer="A", role="A", scope="attribution", disposition="approve",
                     evidence_refs=["CMP-1"], fingerprint="0" * 64)
    rejected = store.review(identifier, reviewer="Ops", role="Operations", scope="operations", disposition="reject",
                            notes="Critical cases not checked", fingerprint=fingerprint)
    assert rejected["approval_state"] == "rejected"


def test_incident_review_approval_never_authorizes_expansion(tmp_path):
    store = DecisionStore(tmp_path / "decisions")
    saved = store.save(assess_decision(analysis(), record(), finance(), requirements(serious_incident_ids=["A1"])))
    assert saved["suggested_action"] == "incident_review"
    done = store.review(saved["decision_id"], reviewer="Ops", role="Operations", scope="operations",
                        disposition="approve", evidence_refs=["INC-2026-11-1"],
                        fingerprint=saved["decision_fingerprint"])
    assert done["approval_state"] == "approved"
    assert done["approval"]["authorizes_expansion"] is False


def test_company_decision_needs_formal_approval_reference(tmp_path):
    store = DecisionStore(tmp_path / "decisions")
    data = analysis(origin="company")
    saved = store.save(assess_decision(data, record(), finance(evidence_status="company_reviewed"), requirements(),
                                       bundle=verify_bundle(make_bundle(tmp_path / "runs", data))))
    assert saved["evidence_label"] == "company"
    reviewed = approve_all(store, saved["decision_id"], saved["decision_fingerprint"])
    assert reviewed["approval_state"] == "awaiting_review"
    assert reviewed["approval"]["missing"] == ["formal_company_approval"]
    with pytest.raises(ValueError, match="placeholder"):
        store.record_company_approval(saved["decision_id"], reference="TBD", recorded_by="PM",
                                      fingerprint=saved["decision_fingerprint"])
    final = store.record_company_approval(saved["decision_id"], reference="CMA-OPS-DEC-2026-114", recorded_by="PM",
                                          fingerprint=saved["decision_fingerprint"])
    assert final["approval_state"] == "approved"


@pytest.mark.parametrize("target", ["decision", "event", "bundle"])
def test_tampered_local_artifacts_are_rejected_on_reopen(tmp_path, target):
    store = DecisionStore(tmp_path / "decisions")
    data = analysis()
    bundle = make_bundle(tmp_path / "runs", data)
    saved = store.save(assess_decision(data, record(), finance(), requirements(), bundle=verify_bundle(bundle)))
    folder = tmp_path / "decisions" / saved["decision_id"]
    if target == "decision":
        content = json.loads((folder / "decision.json").read_text())
        content["bindings"]["service"]["max_critical_rate"] = "0.50"
        (folder / "decision.json").write_text(json.dumps(content))
    elif target == "event":
        path = next((folder / "events").iterdir())
        path.write_text(path.read_text().replace("created", "submitted"))
    else:
        (bundle / "analysis.json").write_text("{}")
    with pytest.raises(ValueError):
        store.open(saved["decision_id"])


def test_cli_assess_save_show_and_review(tmp_path):
    data = analysis()
    data["comparison_records"] = [record()]
    bundle = make_bundle(tmp_path / "runs", data)
    (tmp_path / "req.json").write_text(json.dumps(requirements()))
    (tmp_path / "fin.json").write_text(json.dumps(finance()))
    store = str(tmp_path / "decisions")
    out = StringIO()
    with redirect_stdout(out):
        decisions_main(["--store", store, "assess", "--bundle", str(bundle), "--comparator", "human_baseline",
                        "--candidate", "agent_v2", "--requirements", str(tmp_path / "req.json"),
                        "--finance-package", str(tmp_path / "fin.json"), "--save"])
    saved = json.loads(out.getvalue())
    assert saved["suggested_action"] == "propose_monitored_expansion"
    out = StringIO()
    with redirect_stdout(out):
        decisions_main(["--store", store, "review", saved["decision_id"], "--reviewer", "A", "--role", "Analyst",
                        "--scope", "attribution", "--disposition", "approve", "--evidence-ref", "CMP-REVIEW-9",
                        "--fingerprint", saved["decision_fingerprint"]])
    assert json.loads(out.getvalue())["approval_state"] == "awaiting_review"
    out = StringIO()
    with redirect_stdout(out):
        decisions_main(["--store", store, "show", saved["decision_id"]])
    assert json.loads(out.getvalue())["bundle_check"] == "verified"


# ---------------------------------------------------------------- assistance


def test_assistance_is_off_by_default_and_refuses_company_evidence(tmp_path):
    decision = decide(tmp_path=tmp_path)
    assert request_assistance(decision, "missing_records")["status"] == "disabled"
    company = decide(analysis(origin="company"), tmp_path=tmp_path / "b")
    result = request_assistance(company, "missing_records", enabled=True, provider="openai", allow_billable=True,
                                environ=KEYS, session=NoNetwork())
    assert result["status"] == "refused"
    assert result["deterministic_explanation"].startswith("Suggested action")


def test_assistance_refuses_unreviewed_synthetic_analysis_before_network(tmp_path):
    decision = decide(reqs={}, tmp_path=tmp_path)
    for data in (None, analysis(reviewed=False)):
        result = request_assistance(decision, "missing_records", enabled=True, analysis=data, provider="openai",
                                    allow_billable=True, environ=KEYS, session=NoNetwork())
        assert result["status"] == "refused"


def suggestion(decision, **item):
    base = {"kind": "retest_proposal", "statement": "Retest delay escalation on the failing case.",
            "evidence_ids": ["service_requirements"], "numbers": []}
    base.update(item)
    return {"items": [base]}


@pytest.mark.parametrize("provider, ok", [("openai", openai_ok), ("anthropic", anthropic_ok)])
def test_assistance_accepts_cited_hypotheses_and_rejects_unsupported_content(tmp_path, provider, ok):
    decision = decide(reqs={}, tmp_path=tmp_path)
    content = {"items": [
        {"kind": "missing_record", "statement": "Approval of the limits is the main gap.",
         "evidence_ids": ["service_requirements"], "numbers": []},
        {"kind": "missing_record", "statement": "Ask the service owner for limits.",
         "evidence_ids": ["service_requirements"], "numbers": []},
        {"kind": "discrepancy", "statement": "Escalation timing differs.", "evidence_ids": ["ENQ-UNKNOWN"],
         "numbers": []},
        {"kind": "adverse_group", "statement": "About 37% of cases share one cause.",
         "evidence_ids": ["service_requirements"], "numbers": ["37%"]},
        {"kind": "adverse_group", "statement": "All 200 comparator enquiries were eligible.",
         "evidence_ids": ["service_both_arms"], "numbers": ["200"]},
    ]}
    session = FakeSession(ok(content))
    result = request_assistance(decision, "missing_records", enabled=True, analysis=analysis(), provider=provider, allow_billable=True,
                                environ=KEYS, session=session)
    assert result["status"] == "suggested"
    assert [item["statement"] for item in result["items"]] == [
        "Ask the service owner for limits.", "All 200 comparator enquiries were eligible."]
    assert all(item["status"] == "hypothesis" for item in result["items"])
    assert {reject["reason"] for reject in result["rejected"]} == {
        "approval_claim", "unknown_evidence_reference", "unsupported_number"}
    sent = json.dumps(session.calls[0][1]["json"])
    assert "sk-" not in sent and "Finance reviewer" not in sent
    assert len(session.calls) == 1


def test_provider_refusal_keeps_the_deterministic_explanation(tmp_path):
    decision = decide(reqs={}, tmp_path=tmp_path)
    refusal = FakeResponse(200, {"type": "message", "role": "assistant", "stop_reason": "refusal", "content": [],
                                 "usage": {"input_tokens": 10, "output_tokens": 0}})
    result = request_assistance(decision, "targeted_retest", enabled=True, analysis=analysis(), provider="anthropic",
                                allow_billable=True, environ=KEYS, session=FakeSession(refusal))
    assert result["status"] == "failed" and result["failure"] == "refusal"
    assert "Operating limits are not approved" in result["deterministic_explanation"]
    assert "Open gate service_both_arms" in result["deterministic_explanation"]
    assert result["items"] == []


def test_assistance_budget_and_missing_key_fail_before_network(tmp_path):
    decision = decide(reqs={}, tmp_path=tmp_path)
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        request_assistance(decision, "missing_records", enabled=True, analysis=analysis(), provider="openai", allow_billable=True,
                           environ={}, session=NoNetwork())
    session = FakeSession(openai_ok(suggestion(decision)))
    for _ in range(2):
        request_assistance(decision, "missing_records", enabled=True, analysis=analysis(), provider="openai", allow_billable=True,
                           environ=KEYS, session=session, max_requests=1)
    assert len(session.calls) == 2  # each request builds its own bounded reader


def test_evidence_summary_is_an_allowlist(tmp_path):
    data = analysis()
    data["company_qa"] = {"disagreements": [{"review_id": "Q1", "enquiry_id": "A3", "category": "company_pass_evaluator_fail",
                                             "reviewer": "Private Name", "comment": "secret"}]}
    package = evidence_summary(decide(data, tmp_path=tmp_path), data)
    text = json.dumps(package, default=str)
    assert "Private Name" not in text and "secret" not in text
    assert "Q1" in package["evidence_ids"]
    accepted, rejected = validate_items([{"kind": "discrepancy", "statement": "Check Q1", "evidence_ids": ["Q1"],
                                          "numbers": []}], set(package["evidence_ids"]), set())
    assert accepted and not rejected


# ---------------------------------------------------------------- binding to the compared enquiries


def test_clean_enquiries_outside_the_comparison_cannot_dilute_critical_failures(tmp_path):
    """20 critical failures in 200 compared enquiries stay 10% when 600 clean enquiries are added elsewhere."""
    candidate = [episode(f"A{i}", "agent_v2", critical=i < 20) for i in range(200)]
    outside = [episode(f"X{i}", "agent_v2") for i in range(600)]
    decision = decide(analysis(None, candidate + outside), tmp_path=tmp_path)
    assert decision["suggested_action"] != "propose_monitored_expansion"
    assert gate(decision, "serious_incident")["status"] == "failed"
    assert decision["arms"]["candidate"]["n"] == 200
    assert decision["arms"]["candidate"]["critical_failures"] == 20


def test_later_critical_errors_count_not_only_the_first_reply(tmp_path):
    candidate = [episode(f"A{i}", "agent_v2", any_reply=i < 20) for i in range(200)]
    decision = decide(analysis(None, candidate), tmp_path=tmp_path)
    assert gate(decision, "serious_incident")["status"] == "failed"


def test_comparison_without_its_enquiry_list_cannot_pass(tmp_path):
    bare = record()
    bare.pop("population_ids")
    decision = decide(comparison=bare, tmp_path=tmp_path)
    assert gate(decision, "comparison")["status"] == "open"
    assert decision["suggested_action"] != "propose_monitored_expansion"


def test_downstream_direction_survives_a_sorted_json_round_trip(tmp_path):
    """Saving and reopening a package sorts keys; the downstream delta is read by policy name, not order."""
    package = finance(views={"handling": {"status": "complete", "delta_per_enquiry": "0.80"},
                             "downstream": {"status": "reconciled",
                                            "net_per_enquiry": {"human_baseline": "2.00", "agent_v2": "0.70"}},
                             "scenario": {"status": "conditional", "break_even_per_extra_success": "8.00",
                                          "worst_case": "12.00"}})
    reopened = json.loads(json.dumps(package, sort_keys=True))
    assert list(reopened["views"]["downstream"]["net_per_enquiry"]) == ["agent_v2", "human_baseline"]
    first = decide(package=package, tmp_path=tmp_path)
    second = decide(package=reopened, tmp_path=tmp_path / "b")
    assert first["suggested_action"] == second["suggested_action"]
    assert gate(first, "economic_direction") == gate(second, "economic_direction")
    unnamed = finance(views={**package["views"], "downstream": {"status": "reconciled",
                                                                 "net_per_enquiry": {"x": "1", "y": "0"}}})
    assert decide(package=unnamed, tmp_path=tmp_path / "c")["suggested_action"] != "propose_monitored_expansion"


def test_downstream_difference_for_another_pair_is_rejected(tmp_path):
    views = finance()["views"]
    swapped = {**views, "downstream": {**views["downstream"], "difference": {
        "comparator": "agent_v2", "candidate": "human_baseline", "direction": "candidate_minus_comparator",
        "candidate_minus_comparator": "1.30"}}}
    decision = decide(package=finance(views=swapped), tmp_path=tmp_path)
    assert decision["suggested_action"] != "propose_monitored_expansion"
