"""A reply such as "Please send us your booking number" states nothing, so nothing in it can be wrong.

Scenario S13 as a company's file: the customer gives no number, the AI asks for it, and a second reply answers.
"""

import json
import shutil

import pytest

from evaluator.analysis import analyze_loaded
from evaluator.claim_reader import ReplyClaims, StatusClaim
from evaluator.exports import load_exports
from evaluator.findings import open_questions
from evaluator.quantities import count_quantities
from evaluator.sentence_reader import EXPECTED, HAPPENED, NONE, UNSURE, states_nothing
from evaluator.verification import Verifier
from fields import get_field
from pilot.approval import approve_exports
from test_claim_verification import _declare_company_scenario, _read, _write
from test_company_criteria import EXAMPLE
from test_sentence_reading import Listed
from test_whole_days import _with

SCENARIO = EXAMPLE.parents[2] / "datagen" / "datasets" / "scenarios" / "S13" / "exports"
ASKS = "Could you please share your booking or container number?"
GREETS = "Thank you for contacting us."


def _analyzed(tmp_path, message, *, known=None, empty=(GREETS, ASKS), purpose="clarification", claims=None, reader=True):
    exports = shutil.copytree(SCENARIO, tmp_path / "exports")
    replies, fields = _read(exports / "responses.csv")
    replies[0].update(message_text=message, purpose=purpose)
    _write(exports / "responses.csv", replies, fields)
    contacts, columns = _read(exports / "enquiries.csv")
    contacts[0].update(assigned_arm="agent_v1", assignment_at=contacts[0]["received_at"], root_enquiry_id="ENQ-S13", related_enquiry_id="",
                       contact_relation="initial", assignment_unit_id="ENQ-S13", assignment_method="randomized")
    _write(exports / "enquiries.csv", contacts, [*columns, *(key for key in contacts[0] if key not in columns)])
    _declare_company_scenario(exports)
    metadata = json.loads((exports / "export_metadata.json").read_text(encoding="utf-8"))
    metadata["study_period"] = ["2026-03-01T00:00:00+00:00", "2026-03-31T00:00:00+00:00"]
    (exports / "export_metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    approved = approve_exports(exports, tmp_path / "approved", reviewer="Test reviewer", note="Reviewed the synthetic evidence fixture.")["exports_path"]
    data = load_exports(approved, analysis=True, require_approval=True)
    listed = Listed({GREETS: (NONE, None), ASKS: (NONE, None), **(known or {})}, empty=empty, claims=claims or ReplyClaims())
    policy = _with()
    analysis = analyze_loaded(data, policy, claim_reader=(listed if reader is True else reader))
    first = analysis["enquiries"][0]["checkpoint_result"]["verification"]["replies"][0]
    asked = [row["check"] for row in open_questions(analysis, Verifier(data, policy, claim_reader=listed), priced=("wrong_replies", "eta_hours"))
             if "RSP-S13-AI1" in json.dumps(row)]
    wrong = count_quantities(analysis, eta_tolerance_hours=6)["groups"]["agent_v1"]["lines"]["wrong_replies"]
    return first, asked, "RSP-S13-AI1" in json.dumps(wrong)


@pytest.mark.parametrize("message", [ASKS, f"{GREETS} {ASKS}", f"{GREETS}\n\n{ASKS}\n"])
def test_it_costs_nothing_and_nobody_is_asked_about_it(tmp_path, message):
    first, asked, possible = _analyzed(tmp_path, message)
    assert first["states_nothing"] is True and first["criteria"] == {} and first["critical_failure"] is False
    assert first["reason"] == "The reply only asks the customer for information. It states nothing that could be wrong."
    assert (asked, possible) == ([], False)


@pytest.mark.parametrize(("message", "case"), [
    # What the fixed rules see is enough to keep it open.
    (f"Your container was discharged. {ASKS}", {}),
    (f"It should arrive on 15 March. {ASKS}", {}),
    (f"Is it BKG-T-DELAY? {ASKS}", {}),
    (f"We have opened a case for you. {ASKS}", {}),
    (f"We answer within 24 hours. {ASKS}", {}),
    # A fact in words that only the AI understands.
    (f"She is riding the waves now. {ASKS}", {"known": {"riding": ("departed", HAPPENED)}}),
    (f"She is riding the waves now. {ASKS}", {"known": {"riding": (UNSURE, HAPPENED)}}),
    (f"She is riding the waves now. {ASKS}", {"known": {"riding": (NONE, EXPECTED)}}),  # no status, and the second answer does not agree
    (f"She is riding the waves now. {ASKS}",
     {"known": {"riding": (NONE, None)}, "empty": (GREETS, ASKS, "riding"),
      "claims": ReplyClaims(status_claims=(StatusClaim("departed", "vessel", "She is riding the waves now"),))}),
    # The label of the reply says that it answers.
    (ASKS, {"purpose": "answer"}),
    (ASKS, {"empty": ()}),
    ("", {}),
])
def test_a_fact_in_it_keeps_it_open(tmp_path, message, case):
    first, asked, possible = _analyzed(tmp_path, message, **case)
    assert "states_nothing" not in first and possible and asked


def test_only_sentences_without_room_for_a_fact_skip_the_ai():
    """A promise or an expected time says nothing about the present status, so the AI gets a stricter question for these replies."""
    reader = Listed({ASKS: (NONE, None)}, empty=(ASKS,))
    assert states_nothing(reader, f"{GREETS} We are happy to help! {ASKS}", get_field())
    assert [kind for kind, _ in reader.asked] == ["status", "only_asks"]  # only about the last sentence
    for hidden in ("Thank you for waiting, your box is in Rotterdam.", "Happy to help you find it in Rotterdam.", "Thanks for contacting us about your late box."):
        reader.asked.clear()
        assert not states_nothing(reader, f"{hidden} {ASKS}", get_field()) and reader.asked[-1][0] == "only_asks"


def test_without_the_ai_nothing_is_assumed(tmp_path):
    """The fixed rules know few wordings. That they see no fact in a reply does not prove that there is none."""
    first, _, possible = _analyzed(tmp_path, ASKS, reader=None)
    assert "states_nothing" not in first and first["criteria"]["shipment_identity"]["status"] == "unknown" and possible
