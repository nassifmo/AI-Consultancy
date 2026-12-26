"""How well a first mapping is found for exports whose names we did not design for.

    python -m validation.unknown_format --exports datagen/datasets/tiny/exports --out <folder> --style french [--ollama-model ...]

It writes the same synthetic records in another format, proposes a mapping and compares it with the known answer.
``vendor`` uses the style of ticket systems and of the DCSA tracking standard. ``french`` and ``german`` use names in
that language, day-first times without a time zone and semicolons. ``numbered`` has names that say nothing.
The questions were written with ``vendor`` and ``french``; ``german`` was kept aside to check them.

``first`` is the mapping without any help. ``files_named`` is the mapping after a person says what the files hold that
were still open.
"""

import argparse
from collections import Counter
import csv
from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from pilot.first_mapping import MappingReader, propose_mapping, read_source

ZONE = "Europe/Paris"
LOCAL = {"french", "german"}  # day-first times without a time zone, and semicolons
FILES = {
    "vendor": {"customers": "clients.csv", "shipments": "bookings.csv", "tracking_events": "track_trace.json",
               "enquiries": "helpdesk_tickets.csv", "responses": "ticket_comments.csv", "cases": "escalations.csv",
               "case_history": "escalation_audit.csv", "agent_work": "timesheet.csv", "agent_runs": "assistant_log.jsonl"},
    "french": {"customers": "comptes.csv", "shipments": "dossiers.csv", "tracking_events": "suivi.csv", "enquiries": "demandes.csv",
               "responses": "envois.csv", "cases": "litiges.csv", "case_history": "journal_litiges.csv", "agent_work": "activite.csv"},
    "german": {"customers": "kunden.csv", "shipments": "buchungen.csv", "tracking_events": "sendungsverlauf.csv", "enquiries": "anfragen.csv",
               "responses": "antworten.csv", "cases": "reklamationen.csv", "case_history": "reklamation_verlauf.csv",
               "agent_work": "arbeitszeiten.csv"},
}
COLUMNS = {
    "vendor": {
        "customers": {"customer_id": "org_id", "segment": "plan", "country": "country_code", "preferred_channel": "contact_pref"},
        "shipments": {"booking_ref": "carrierBookingReference", "bl_ref": "transportDocumentReference", "container_refs": "equipmentReferences",
                      "customer_id": "org_id", "origin": "portOfLoading", "destination": "portOfDischarge",
                      "planned_departure": "plannedDepartureDate", "planned_arrival": "plannedArrivalDate"},
        "tracking_events": {"event_id": "eventID", "booking_ref": "carrierBookingReference", "container_ref": "equipmentReference",
                            "event_type": "eventType", "event_type_code": "transportEventTypeCode", "classifier": "eventClassifierCode",
                            "event_datetime": "eventDateTime", "event_created_datetime": "eventCreatedDateTime", "location": "UNLocationCode"},
        "enquiries": {"enquiry_id": "id", "customer_id": "requester_org", "channel": "via", "received_at": "created_at",
                      "stated_reference": "custom_ref", "enquiry_type": "ticket_form", "language": "locale", "customer_message": "description"},
        "responses": {"response_id": "comment_id", "enquiry_id": "ticket_id", "case_id": "escalation_id", "sent_at": "created_at",
                      "actor_type": "author_role", "actor_id": "author_id", "purpose": "macro", "shipment_reference": "custom_ref",
                      "claimed_status": "status_given", "claimed_eta": "eta_given", "message_text": "body"},
        "cases": {"case_id": "escalation_id", "enquiry_id": "ticket_id", "opened_at": "created_at", "reason": "group", "owner_id": "assignee_id",
                  "priority": "urgency", "closed_at": "solved_at", "closure_code": "resolution"},
        "case_history": {"history_id": "audit_id", "case_id": "escalation_id", "changed_at": "created_at", "field": "field_name",
                         "old_value": "previous_value", "new_value": "value", "changed_by": "author_id"},
        "agent_work": {"work_id": "entry_id", "enquiry_id": "ticket_id", "case_id": "escalation_id", "agent_id": "user_id",
                       "accepted_at": "started_at", "closed_at": "stopped_at", "active_seconds": "time_spent", "handle_seconds": "total_time",
                       "acw_seconds": "wrap_up", "activity": "task", "measurement_method": "source"},
        "agent_runs": {"run_id": "session", "enquiry_id": "ticket_id", "agent_version": "release", "started_at": "begin", "ended_at": "finish",
                       "steps": "calls", "claimed_status": "status_given", "claimed_eta": "eta_given", "response_text": "final_text",
                       "self_reported_outcome": "self_rating", "handoff_flag": "passed_to_staff", "tokens_in": "prompt_tokens",
                       "tokens_out": "completion_tokens", "voice_seconds": "audio_length"},
    },
    "french": {
        "customers": {"customer_id": "code_client", "segment": "categorie", "country": "pays", "preferred_channel": "canal_prefere"},
        "shipments": {"booking_ref": "numero_reservation", "bl_ref": "connaissement", "container_refs": "conteneurs", "customer_id": "code_client",
                      "origin": "port_depart", "destination": "port_arrivee", "planned_departure": "depart_prevu", "planned_arrival": "arrivee_prevue"},
        "tracking_events": {"event_id": "id_evenement", "booking_ref": "numero_reservation", "container_ref": "conteneur",
                            "event_type": "famille", "event_type_code": "mouvement", "classifier": "nature", "event_datetime": "date_evenement",
                            "event_created_datetime": "date_saisie", "location": "lieu"},
        "enquiries": {"enquiry_id": "numero_demande", "customer_id": "code_client", "channel": "canal", "received_at": "date_reception",
                      "stated_reference": "reference_citee", "enquiry_type": "motif", "language": "langue", "customer_message": "texte_client"},
        "responses": {"response_id": "numero_envoi", "enquiry_id": "numero_demande", "case_id": "numero_litige", "sent_at": "date_envoi",
                      "actor_type": "emetteur", "actor_id": "identifiant_emetteur", "purpose": "objet", "shipment_reference": "dossier",
                      "claimed_status": "statut_annonce", "claimed_eta": "arrivee_annoncee", "message_text": "texte_envoye"},
        "cases": {"case_id": "numero_litige", "enquiry_id": "numero_demande", "opened_at": "date_ouverture", "reason": "motif",
                  "owner_id": "responsable", "priority": "priorite", "closed_at": "date_cloture", "closure_code": "issue"},
        "case_history": {"history_id": "id_modification", "case_id": "numero_litige", "changed_at": "date_modification", "field": "champ",
                         "old_value": "ancienne_valeur", "new_value": "nouvelle_valeur", "changed_by": "auteur"},
        "agent_work": {"work_id": "id_tache", "enquiry_id": "numero_demande", "case_id": "numero_litige", "agent_id": "matricule",
                       "accepted_at": "debut", "closed_at": "fin", "active_seconds": "temps_actif", "handle_seconds": "duree_totale",
                       "acw_seconds": "temps_cloture", "activity": "type_tache", "measurement_method": "mode_mesure"},
    },
    "german": {
        "customers": {"customer_id": "kundennummer", "segment": "kundengruppe", "country": "land", "preferred_channel": "bevorzugter_kanal"},
        "shipments": {"booking_ref": "buchungsnummer", "bl_ref": "konnossement", "container_refs": "containernummern", "customer_id": "kundennummer",
                      "origin": "ladehafen", "destination": "loeschhafen", "planned_departure": "geplante_abfahrt",
                      "planned_arrival": "geplante_ankunft"},
        "tracking_events": {"event_id": "ereignisnummer", "booking_ref": "buchungsnummer", "container_ref": "containernummer",
                            "event_type": "bereich", "event_type_code": "ereignis", "classifier": "zeitart", "event_datetime": "ereigniszeit",
                            "event_created_datetime": "erfasst_am", "location": "ort"},
        "enquiries": {"enquiry_id": "anfragenummer", "customer_id": "kundennummer", "channel": "eingangskanal", "received_at": "eingegangen_am",
                      "stated_reference": "genannte_nummer", "enquiry_type": "thema", "language": "sprache", "customer_message": "kundentext"},
        "responses": {"response_id": "antwortnummer", "enquiry_id": "anfragenummer", "case_id": "reklamationsnummer", "sent_at": "gesendet_am",
                      "actor_type": "absenderart", "actor_id": "absender", "purpose": "zweck", "shipment_reference": "betroffene_buchung",
                      "claimed_status": "genannter_status", "claimed_eta": "genannte_ankunft", "message_text": "antworttext"},
        "cases": {"case_id": "reklamationsnummer", "enquiry_id": "anfragenummer", "opened_at": "eroeffnet_am", "reason": "grund",
                  "owner_id": "bearbeiter", "priority": "dringlichkeit", "closed_at": "abgeschlossen_am", "closure_code": "ergebnis"},
        "case_history": {"history_id": "aenderungsnummer", "case_id": "reklamationsnummer", "changed_at": "geaendert_am", "field": "feld",
                         "old_value": "alter_wert", "new_value": "neuer_wert", "changed_by": "geaendert_von"},
        "agent_work": {"work_id": "vorgangsnummer", "enquiry_id": "anfragenummer", "case_id": "reklamationsnummer", "agent_id": "mitarbeiter",
                       "accepted_at": "beginn", "closed_at": "ende", "active_seconds": "aktive_zeit", "handle_seconds": "gesamtzeit",
                       "acw_seconds": "nachbearbeitung", "activity": "taetigkeit", "measurement_method": "erfassungsart"},
    },
}
VALUES = {
    "vendor": {("enquiries", "enquiry_type"): {"status": "Track a shipment", "delay": "Late shipment", "documents": "Paperwork", "other": "Anything else"},
               ("responses", "actor_type"): {"ai_agent": "virtual_assistant", "human": "employee"},
               ("responses", "purpose"): {"answer": "First answer", "case_update": "Progress update", "correction": "Corrected answer"}},
    "french": {("enquiries", "enquiry_type"): {"status": "Suivi", "delay": "Retard", "documents": "Documents", "other": "Autre"},
               ("responses", "actor_type"): {"ai_agent": "Robot", "human": "Conseiller"},
               ("responses", "purpose"): {"answer": "Réponse", "case_update": "Mise à jour", "correction": "Correction"},
               ("tracking_events", "classifier"): {"ACT": "Réel", "PLN": "Planifié", "EST": "Estimé"}},
    "german": {("enquiries", "enquiry_type"): {"status": "Sendungsstatus", "delay": "Verspätung", "documents": "Papiere", "other": "Sonstiges"},
               ("responses", "actor_type"): {"ai_agent": "KI", "human": "Mensch"},
               ("responses", "purpose"): {"answer": "Antwort", "case_update": "Zwischenstand", "correction": "Berichtigung"},
               ("tracking_events", "classifier"): {"ACT": "Ist", "PLN": "Plan", "EST": "Erwartet"}},
}
STEPS = {"step_no": "n", "tool_name": "function", "tool_input": "args", "tool_output": "answer", "snapshot_time": "data_as_of", "success": "worked"}


def _read(path):
    if path.suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8"))
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _local_time(value):
    try:
        return datetime.fromisoformat(value).astimezone(ZoneInfo(ZONE)).strftime("%d/%m/%Y %H:%M:%S")
    except (TypeError, ValueError):
        return value


def rename(exports, folder, style):
    """Write one export in another format. Returns {file: (table, {column: field})}, the known answer."""
    folder.mkdir(parents=True)
    answer = {}
    names = FILES.get(style, FILES["vendor"])
    for number, (table, filename) in enumerate(names.items(), 1):
        source = next(path for path in (exports / f"{table}.csv", exports / f"{table}.json") if path.exists())
        columns = COLUMNS.get(style, COLUMNS["vendor"])[table]
        if style == "numbered":
            filename = f"extract_{number}{Path(filename).suffix}"
            columns = {field: f"F{place:02}" for place, field in enumerate(columns, 1)}
        words = VALUES.get(style, {})
        rows = []
        for record in _read(source):
            row = {}
            for field, name in columns.items():
                value = record.get(field)
                value = words[table, field].get(value, value) if (table, field) in words else value
                if field == "steps":
                    value = [{(STEPS[key] if style == "vendor" else key): part for key, part in step.items()} for step in value]
                row[name] = _local_time(value) if style in LOCAL and field.endswith(("_at", "_datetime", "departure", "arrival", "_eta")) else value
            rows.append(row)
        path = folder / filename
        if path.suffix == ".json":
            path.write_text(json.dumps({"meta": {"pages": 1}, "events": rows}), encoding="utf-8")
        elif path.suffix == ".jsonl":
            path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        else:
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(columns.values()), delimiter=";" if style in LOCAL else ",")
                writer.writeheader()
                writer.writerows(rows)
        answer[filename] = (table, {name: field for field, name in columns.items()})
    return answer


def compare(proposal, answer, empty=()):
    """Right, wrong and open: once for the files and once for the columns. An empty column cannot be recognised."""
    files = {name: proposal["files"].get(name, {}).get("table") for name in answer}
    found = {(item["file"], item["column"]): item["field"] for item in proposal["columns"] if item["column"]}
    detail = []
    for name, (table, columns) in answer.items():
        for column, field in columns.items():
            picked = found.get((name, column))
            state = "empty" if (name, column) in empty else "open" if picked is None else "right" if files[name] == table and picked == field else "wrong"
            detail.append({"file": name, "column": column, "field": field, "picked": picked, "state": state})
    states = Counter("open" if files[name] is None else "right" if files[name] == table else "wrong" for name, (table, _) in answer.items())
    return {"files": dict(states), "columns": dict(Counter(item["state"] for item in detail)),
            "not_right": [item for item in detail if item["state"] in {"open", "wrong"}]}


def run(exports, out, style, model=None):
    answer = rename(exports, out / style, style)
    options = {"timezone": ZONE, "day_first": True} if style in LOCAL else {}
    tables, _ = read_source(out / style)
    empty = {(name, path) for name, table in tables.items() for path, column in table.columns.items() if column.kind == "empty"}
    result, named = {}, {}
    for stage in ("first", "files_named"):
        reader = MappingReader(model) if model else None
        try:
            proposal = propose_mapping(out / style, reader, table_names=named, **options)
        except ValueError as error:
            result[stage], found = {"stopped": str(error)}, {}
        else:
            found = {name: item["table"] for name, item in proposal["files"].items() if item["table"]}
            result[stage] = {**compare(proposal, answer, empty), "model_calls": proposal["model_calls"],
                             "questions": [item["question"] for item in proposal["profile"]["metadata"]["mapping_review"]["questions"]],
                             "failed_checks": [check for check in proposal["checks"] if check["state"] == "failed"]}
        if found.keys() >= answer.keys():
            break
        named = {name: found.get(name, table) for name, (table, _) in answer.items()}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--exports", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="Folder for the renamed files and the result.")
    parser.add_argument("--style", choices=[*FILES, "numbered"], required=True)
    parser.add_argument("--ollama-model", help="Local model. Without it only names and values are used.")
    options = parser.parse_args(argv)
    result = run(options.exports, options.out, options.style, options.ollama_model)
    for stage, found in result.items():
        print(options.style, stage, json.dumps({key: value for key, value in found.items()
                                                if key in {"stopped", "files", "columns", "model_calls"}}))
    (options.out / f"{options.style}.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
