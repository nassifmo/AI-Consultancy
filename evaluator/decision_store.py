"""Local, git-ignored, append-only store for suggested decisions and their review records.

Layout (default root ``decisions/``)::

    decisions/<decision_id>/decision.json          immutable, content-addressed draft
    decisions/<decision_id>/events/<seq>-<sha12>.json   append-only events

``decision.json`` is published with the same staged-directory rename as the analysis run
bundles (``evaluator.reporting.write_run_bundle``). Events are created exclusively and named by
their content hash, so an edited or reordered record is detected on reopen. Reopening also
re-verifies the bound analysis run bundle against its recorded artifact hashes.

Review state is derived, never stored: ``draft``, ``awaiting_review``, ``approved``, ``rejected``
or ``superseded`` (a newer decision exists for the same pair, comparison, outcome and run).
Named entries are reviewer attestations. A real operational decision also needs a formal company
approval reference. Nothing here changes a deployment.
"""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .decisions import ACTIONS, REVIEW_SCOPES, _real_reference, verify_bundle
from .reporting import _json


DECISION_FILE = "decision.json"
EVENTS = "events"
MAX_TEXT = 4000
# Which reviewers must approve before a suggested action counts as approved. Approval of an
# incident response or a retest never authorizes an expansion.
REQUIRED_SCOPES = {
    "propose_monitored_expansion": set(REVIEW_SCOPES),
    "incident_review": {"operations"},
    "targeted_retest": {"operations"},
    "collect_evidence": {"attribution"},
    "continue_controlled_trial": {"attribution"},
    "retain_comparator": {"service_owner"},
}
SERVICE_OWNER_TERMS = ("operating_limits", "monitored_scope", "next_review", "stop_rollback")
ATTESTATION = ("Reviewer attestation recorded in a local store. It is not a formal company approval "
               "and does not change any deployment.")


def _now():
    return datetime.now(UTC).isoformat()


def _text(value, label, *, required=True, limit=MAX_TEXT):
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value.strip()) or len(value) > limit:
        raise ValueError(f"Supply {label} as text up to {limit:,} characters.")
    return value.strip()


class DecisionStore:
    def __init__(self, root="decisions"):
        self.root = Path(root)

    # ------------------------------------------------------------ paths and integrity

    def _directory(self, decision_id):
        if not isinstance(decision_id, str) or len(decision_id) != 24 or not all(
                char in "0123456789abcdef" for char in decision_id):
            raise ValueError("Unknown decision ID.")
        path = self.root / decision_id
        if path.is_symlink() or not path.is_dir():
            raise ValueError("Unknown decision ID.")
        return path

    def _read_decision(self, decision_id):
        path = self._directory(decision_id) / DECISION_FILE
        if path.is_symlink() or not path.is_file():
            raise ValueError("The saved decision is missing.")
        payload = path.read_bytes()
        decision = json.loads(payload)
        from .decisions import canonical_hash

        if decision.get("decision_id") != decision_id or canonical_hash(decision.get("bindings")) != decision_id:
            raise ValueError("The saved decision has been altered: its bindings no longer match its ID.")
        return decision, sha256(payload).hexdigest()

    def _events(self, decision_id, fingerprint):
        folder = self._directory(decision_id) / EVENTS
        events = []
        if not folder.exists():
            return events
        for path in sorted(folder.iterdir()):
            payload = path.read_bytes()
            stem = path.stem
            if path.is_symlink() or "-" not in stem or sha256(payload).hexdigest()[:12] != stem.split("-", 1)[1]:
                raise ValueError(f"The review record {path.name} has been altered.")
            event = json.loads(payload)
            if event.get("decision_fingerprint") != fingerprint:
                raise ValueError(f"The review record {path.name} refers to a different decision version.")
            if int(stem.split("-", 1)[0]) != len(events):
                raise ValueError("The review records are out of sequence.")
            events.append(event)
        return events

    def _append(self, decision_id, event):
        folder = self._directory(decision_id) / EVENTS
        folder.mkdir(exist_ok=True)
        payload = _json(event)
        sequence = len([path for path in folder.iterdir()])
        name = f"{sequence:06d}-{sha256(payload).hexdigest()[:12]}.json"
        with open(folder / name, "xb") as stream:  # never overwrite
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        return event

    # ------------------------------------------------------------ publishing

    def save(self, decision):
        """Publish a draft atomically. Identical inputs reuse the existing decision."""
        if not isinstance(decision, dict) or not decision.get("decision_id"):
            raise ValueError("Supply a decision produced by assess_decision.")
        self.root.mkdir(parents=True, exist_ok=True)
        decision = {**decision, "approval_state": "draft"}
        payload = _json(decision)
        destination = self.root / decision["decision_id"]
        if destination.exists() or destination.is_symlink():
            existing, _ = self._read_decision(decision["decision_id"])
            if existing.get("bindings") != decision["bindings"]:
                raise FileExistsError("A different decision occupies this ID.")
            return self.open(decision["decision_id"])
        with TemporaryDirectory(dir=self.root, prefix=".staging-") as temporary:
            staged = Path(temporary) / "decision"
            staged.mkdir()
            (staged / DECISION_FILE).write_bytes(payload)
            (staged / EVENTS).mkdir()
            try:
                staged.rename(destination)
            except OSError:
                if not destination.exists():
                    raise
                return self.open(decision["decision_id"])
        self._append(decision["decision_id"], {"kind": "created", "at": _now(),
                                               "decision_fingerprint": sha256(payload).hexdigest()})
        return self.open(decision["decision_id"])

    # ------------------------------------------------------------ reading

    def open(self, decision_id, *, verify_artifacts=True):
        """Reopen a decision, verify its records and bundle, and derive its review state."""
        decision, fingerprint = self._read_decision(decision_id)
        events = self._events(decision_id, fingerprint)
        bundle_check = None
        if verify_artifacts and decision.get("bundle_path"):
            bundle = verify_bundle(decision["bundle_path"])
            if (bundle["bundle_sha256"] != decision["bindings"]["bundle"]["bundle_sha256"]
                    or bundle["artifacts"] != decision.get("bundle_artifacts")):
                raise ValueError("The analysis run bundle no longer matches this decision.")
            bundle_check = "verified"
            if decision.get("recommendation"):
                from .recommend import verify_recommendation

                if verify_recommendation(decision["recommendation"]["path"]) != decision["recommendation"]["sha256"]:
                    raise ValueError("The recommendation no longer matches this proposal.")
        elif decision.get("bundle_path") is None:
            bundle_check = "not_bound"
        approval = self._approval(decision, events)
        return {**decision, "approval_state": approval["state"], "approval": approval,
                "decision_fingerprint": fingerprint, "bundle_check": bundle_check, "events": events}

    def history(self, lineage_key):
        """All saved decisions for one pair, comparison, outcome and run, oldest first."""
        found = []
        if not self.root.is_dir():
            return found
        for path in self.root.iterdir():
            if path.name.startswith(".") or not (path / DECISION_FILE).is_file():
                continue
            decision, fingerprint = self._read_decision(path.name)
            if decision.get("lineage_key") == lineage_key:
                created = self._events(path.name, fingerprint)
                found.append((created[0]["at"] if created else "", path.name))
        return [identifier for _, identifier in sorted(found)]

    def _choice(self, decision, events):
        """The state of a proposal of the ranking: a draft until the company records what it decided."""
        lineage = self.history(decision["lineage_key"])
        newer = lineage[lineage.index(decision["decision_id"]) + 1:] if decision["decision_id"] in lineage else []
        choices = [event for event in events if event["kind"] == "company_choice"]
        return {"state": "superseded" if newer else "decided" if choices else "draft", "choice": choices[-1] if choices else None,
                "suggested_action": decision["suggested_action"], "superseded_by": newer[-1] if newer else None, "label": ATTESTATION,
                "evidence_label": decision.get("evidence_label"), "authorizes_expansion": False, "authorizes_deployment_change": False}

    def _approval(self, decision, events):
        if decision.get("kind") == "ranking":
            return self._choice(decision, events)
        action = decision["suggested_action"]
        reviews = [event for event in events if event["kind"] == "review"]
        approvals = {event["scope"] for event in reviews if event["disposition"] == "approve"}
        rejections = [event for event in reviews if event["disposition"] == "reject"]
        company = [event for event in events if event["kind"] == "company_approval"]
        required = REQUIRED_SCOPES[action]
        missing = sorted(required - approvals)
        if action == "propose_monitored_expansion" and decision.get("evidence_label") != "illustrative" and not company:
            missing.append("formal_company_approval")
        lineage = self.history(decision["lineage_key"])
        own = lineage.index(decision["decision_id"]) if decision["decision_id"] in lineage else -1
        superseded_by = lineage[own + 1:] if own >= 0 else []
        if superseded_by:
            state = "superseded"
        elif rejections:
            state = "rejected"
        elif not missing:
            state = "approved"
        elif reviews or any(event["kind"] == "submitted" for event in events):
            state = "awaiting_review"
        else:
            state = "draft"
        return {
            "state": state, "suggested_action": action, "required_scopes": sorted(required),
            "missing": missing, "reviews": reviews, "company_approvals": company,
            "superseded_by": superseded_by[-1] if superseded_by else None,
            "label": ATTESTATION, "evidence_label": decision.get("evidence_label"),
            "authorizes_expansion": state == "approved" and action == "propose_monitored_expansion",
            "authorizes_deployment_change": False,
        }

    # ------------------------------------------------------------ recording

    def _current(self, decision_id, fingerprint):
        current = self.open(decision_id)
        if fingerprint != current["decision_fingerprint"]:
            raise ValueError("Stale review: the decision you reviewed is not the saved version.")
        if current["approval_state"] == "superseded":
            raise ValueError("This decision has been superseded. Review the current draft.")
        return current

    def submit(self, decision_id, *, submitted_by):
        current = self.open(decision_id)
        self._append(decision_id, {"kind": "submitted", "at": _now(), "by": _text(submitted_by, "the submitter", limit=120),
                                   "decision_fingerprint": current["decision_fingerprint"]})
        return self.open(decision_id)

    def review(self, decision_id, *, reviewer, role, scope, disposition, notes="", evidence_refs=(), fingerprint,
               service_owner_terms=None):
        """Append a reviewer attestation for the exact decision version reviewed."""
        current = self._current(decision_id, fingerprint)
        if current.get("kind") == "ranking":
            raise ValueError("This is a proposal of the ranking. Record what the company decides with choose.")
        if scope not in REVIEW_SCOPES:
            raise ValueError("Choose a review scope: " + ", ".join(REVIEW_SCOPES) + ".")
        if disposition not in {"approve", "reject"}:
            raise ValueError("The disposition must be approve or reject.")
        refs = list(evidence_refs or ())
        if not all(isinstance(ref, str) and len(ref) <= 500 for ref in refs):
            raise ValueError("Evidence references must be text.")
        if disposition == "approve" and (not refs or not all(_real_reference(ref) for ref in refs)):
            raise ValueError("An approval needs at least one real evidence reference, not a placeholder.")
        terms = None
        if scope == "service_owner" and disposition == "approve" \
                and current["suggested_action"] == "propose_monitored_expansion":
            if not isinstance(service_owner_terms, dict) or not all(
                    _real_reference(service_owner_terms.get(key)) for key in SERVICE_OWNER_TERMS):
                raise ValueError("The service owner must record operating limits, monitored scope, next review "
                                 "and stop or rollback conditions.")
            terms = {key: service_owner_terms[key].strip() for key in SERVICE_OWNER_TERMS}
        self._append(decision_id, {
            "kind": "review", "at": _now(), "label": "reviewer_attestation",
            "reviewer": _text(reviewer, "the reviewer", limit=120), "role": _text(role, "the role", limit=120),
            "scope": scope, "disposition": disposition, "notes": _text(notes, "notes", required=False),
            "evidence_refs": refs, "service_owner_terms": terms,
            "decision_fingerprint": current["decision_fingerprint"],
        })
        return self.open(decision_id)

    def choose(self, decision_id, *, option, step, chosen_by, role, reason, reference, fingerprint):
        """Append what the company decided on a proposal of the ranking, whether it follows the proposal or not."""
        current = self._current(decision_id, fingerprint)
        if current.get("kind") != "ranking":
            raise ValueError("This decision needs reviews, not a choice between the ranked options.")
        if option not in current["options"]:
            raise ValueError(f"Choose one of the compared options: {', '.join(current['options'])}.")
        if step not in ACTIONS:
            raise ValueError(f"Choose a next step: {', '.join(ACTIONS)}.")
        if not _real_reference(reference):
            raise ValueError("Name where this decision is recorded, not a placeholder.")
        self._append(decision_id, {
            "kind": "company_choice", "at": _now(), "option": option, "next_step": step,
            "follows_proposal": (step == current["suggested_action"] and option in current["proposed_options"]
                                 if current["suggested_action"] and current["proposed_options"] else None),
            "over_a_limit": option in current["over_a_limit"], "chosen_by": _text(chosen_by, "who decided", limit=120),
            "role": _text(role, "the role", limit=120), "reason": _text(reason, "the reason"), "reference": reference.strip(),
            "decision_fingerprint": current["decision_fingerprint"]})
        return self.open(decision_id)

    def record_company_approval(self, decision_id, *, reference, recorded_by, fingerprint):
        current = self._current(decision_id, fingerprint)
        if not _real_reference(reference):
            raise ValueError("Record the formal company approval reference, not a placeholder.")
        self._append(decision_id, {"kind": "company_approval", "at": _now(), "reference": reference.strip(),
                                   "recorded_by": _text(recorded_by, "who recorded it", limit=120),
                                   "decision_fingerprint": current["decision_fingerprint"]})
        return self.open(decision_id)
