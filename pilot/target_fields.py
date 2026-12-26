"""What each evaluator table holds, in plain words, for proposing a first mapping of an unknown export."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Target:
    """One evaluator field: what it means, what its column must look like and the names it often has."""

    kind: str  # id, link, time, number, true_false, category, text, message, list, steps
    meaning: str
    names: tuple[str, ...] = ()
    link: str | None = None  # the table whose record ID this column repeats
    values: dict[str, tuple[str, ...]] = field(default_factory=dict)  # evaluator value -> words companies use


@dataclass(frozen=True)
class Table:
    """One evaluator table. No label starts with "a": a model that wants to write "a booking" would pick it."""

    label: str
    description: str
    fields: dict[str, Target]


SENDERS = {"ai_agent": ("ai", "bot", "robot", "chatbot", "virtual agent", "virtual assistant", "ai assistant"),
           "human": ("person", "staff", "employee", "human agent", "live agent")}
STEP_FIELDS = {
    "step_no": Target("number", "position of the step in the run", ("step", "index", "sequence", "order")),
    "tool_name": Target("text", "tool or operation that was used", ("tool", "operation", "action", "function")),
    "tool_input": Target("any", "what was sent to the tool", ("input", "arguments", "request", "parameters")),
    "tool_output": Target("any", "what the tool returned", ("output", "returned", "result", "response")),
    "snapshot_time": Target("time", "time of the information the tool returned", ("observed at", "as of", "data time")),
    "success": Target("true_false", "whether the step worked", ("ok", "succeeded", "is success")),
}
TARGETS = {
    "customers": Table("customer", "one row per customer or customer account", {
        "customer_id": Target("id", "customer number", ("customer", "account", "account id", "account number", "client id")),
        "segment": Target("text", "customer group or size", ("customer segment", "tier")),
        "country": Target("text", "customer's country", ("country code",)),
        "preferred_channel": Target("text", "contact channel the customer prefers"),
    }),
    "shipments": Table("shipment", "one row per shipment or booking, with its route and planned dates", {
        "booking_ref": Target("id", "booking or shipment number that other files use",
                              ("booking", "booking number", "booking reference", "carrier booking reference", "shipment id", "shipment number")),
        "customer_id": Target("link", "customer of the shipment", ("customer", "account", "account id", "account number", "client id"), "customers"),
        "bl_ref": Target("text", "bill of lading number", ("bl number", "bill of lading", "transport document reference")),
        "container_refs": Target("list", "container numbers of the shipment", ("containers", "container numbers", "equipment references")),
        "origin": Target("text", "port or place of departure", ("pol", "port of loading", "from")),
        "destination": Target("text", "port or place of arrival", ("pod", "port of discharge", "to")),
        "planned_departure": Target("time", "planned departure time", ("etd", "scheduled departure")),
        "planned_arrival": Target("time", "planned arrival time at first planning", ("scheduled arrival",)),
    }),
    "tracking_events": Table("tracking event", "one row per tracking event: a movement of a shipment that happened, is planned or is expected", {
        "event_id": Target("id", "number of the tracking event"),
        "booking_ref": Target("link", "booking or shipment number of the event",
                              ("booking", "booking number", "booking reference", "carrier booking reference", "shipment id", "shipment number"), "shipments"),
        "container_ref": Target("text", "container number of the event", ("container", "container number", "equipment reference")),
        "event_type": Target("category", "kind of event: transport, equipment or shipment document", (), None, {
            "TRANSPORT": ("vessel",), "EQUIPMENT": ("container",), "SHIPMENT": ("document",)}),
        "event_type_code": Target("category", "which movement or step it was, such as departure or unloading",
                                  ("transport event type code", "event code", "milestone", "movement"), None, {
            "ARRI": ("arrival", "arrived", "vessel arrival"), "DEPA": ("departure", "departed", "vessel departure"),
            "LOAD": ("loaded", "loading"), "DISC": ("discharged", "discharge", "unloaded", "unloading"),
            "GTIN": ("gate in", "gated in"), "GTOT": ("gate out", "gated out"), "CONF": ("confirmed", "booking confirmed"),
            "ISSU": ("issued",), "RELS": ("released", "release")}),
        "classifier": Target("category", "whether the event happened, is planned or is only estimated",
                             ("event classifier", "event classifier code", "time type"), None, {
            "ACT": ("actual", "happened"), "PLN": ("planned", "scheduled"), "EST": ("estimated", "expected", "forecast")}),
        "event_datetime": Target("time", "when the movement happened, or is planned or expected to happen",
                                 ("event date time", "event time", "occurred at")),
        "event_created_datetime": Target("time", "when this tracking record was written into the system",
                                         ("event created date time", "recorded at", "created at", "logged at")),
        "event_available_datetime": Target("time", "when support staff could first see this record", ("published at", "visible from")),
        "location": Target("text", "place of the event", ("event location", "port", "place", "un location code")),
    }),
    "enquiries": Table("customer request", "one row per customer request or ticket, as the customer sent it", {
        "enquiry_id": Target("id", "ticket or request number",
                             ("ticket", "ticket id", "ticket number", "inquiry id", "request id", "case number")),
        "customer_id": Target("link", "customer who wrote", ("customer", "account", "account id", "account number", "client id", "requester id"),
                              "customers"),
        "received_at": Target("time", "when the customer's request arrived", ("created at", "received", "opened at", "created date")),
        "enquiry_type": Target("category", "topic of the request", ("topic", "type", "category", "ticket type", "reason"), None, {
            "status": ("tracking", "shipment status", "track and trace", "where is my shipment"),
            "delay": ("late", "late shipment", "delayed", "delayed shipment"),
            "documents": ("document", "documentation"), "other": ("general",)}),
        "customer_message": Target("message", "text the customer wrote", ("message", "description", "body", "text", "question")),
        "channel": Target("text", "how the customer wrote or called", ("origin", "source", "via")),
        "stated_reference": Target("text", "shipment or container number the customer gave",
                                   ("reference", "shipment reference", "booking reference", "booking number")),
        "language": Target("text", "language of the request", ("locale",)),
    }),
    "responses": Table("reply to a customer", "one row per reply that the company or its AI sent to a customer", {
        "response_id": Target("id", "number of the reply", ("reply id", "message id", "comment id")),
        "enquiry_id": Target("link", "ticket or request that was answered",
                             ("ticket", "ticket id", "ticket number", "inquiry id", "request id", "case number"), "enquiries"),
        "case_id": Target("link", "follow-up case of the reply", ("escalation id",), "cases"),
        "sent_at": Target("time", "when the reply was sent", ("sent", "sent date", "created at", "message date")),
        "actor_type": Target("category", "whether an AI or a person wrote the reply", ("sender type", "author type", "sent by type"), None, SENDERS),
        "actor_id": Target("text", "account or name that sent the reply", ("sender", "author", "author id", "sent by", "agent", "agent id")),
        "purpose": Target("category", "what the reply was for", ("reply type", "reply purpose"), None, {
            "answer": ("response", "information"), "correction": ("corrected answer",), "case_update": ("follow up", "update"),
            "clarification": ("question to customer",), "acknowledgement": ("auto acknowledgement", "receipt")}),
        "message_text": Target("message", "text of the reply", ("message", "body", "text", "reply", "reply text", "content")),
        "shipment_reference": Target("text", "shipment number the reply was about", ("booking reference", "booking number")),
        "container_reference": Target("text", "container number the reply was about", ("container", "container number")),
        "claimed_status": Target("text", "shipment status stated in the reply", ("stated status",)),
        "claimed_eta": Target("time", "arrival time stated in the reply", ("stated eta", "eta given")),
    }),
    "messages": Table("message in a conversation", "one row per message of a conversation, with messages from customers and from the company in the same file", {
        "message_id": Target("id", "number of the message", ("comment id",)),
        "conversation_id": Target("conversation", "conversation or ticket the message belongs to", ("thread id", "ticket id", "ticket number", "chat id")),
        "sent_at": Target("time", "when the message was sent", ("sent", "created at", "message date")),
        "sender_side": Target("category", "whether the customer or the company wrote it", ("direction", "sent by", "side"), None, {
            "customer": ("inbound", "incoming", "client", "end user"), "company": ("outbound", "outgoing", "support")}),
        "sender_kind": Target("category", "whether an AI or a person wrote it", ("sender type", "author type"), None, SENDERS),
        "sender_id": Target("text", "account or name of the sender", ("sender", "author", "author id")),
        "message_text": Target("message", "text of the message", ("message", "body", "text", "content")),
    }),
    "cases": Table("escalation case", "one row per follow-up case or escalation that staff opened after a request", {
        "case_id": Target("id", "number of the follow-up case", ("escalation id",)),
        "enquiry_id": Target("link", "request that led to the case", ("ticket", "ticket id", "ticket number", "inquiry id", "parent ticket"), "enquiries"),
        "opened_at": Target("time", "when the case was opened", ("opened", "created at", "opened date")),
        "closed_at": Target("time", "when the case was closed", ("closed", "resolved at", "closed date")),
        "reason": Target("text", "why the case was opened", ("escalation reason",)),
        "owner_id": Target("text", "person or team responsible", ("owner", "assignee", "assignee id")),
        "priority": Target("text", "priority of the case", ("urgency",)),
        "closure_code": Target("text", "how the case ended", ("resolution", "resolution code")),
    }),
    "case_history": Table("change to a case", "one row per change to a follow-up case, with the old and the new value", {
        "history_id": Target("id", "number of the change", ("change id",)),
        "case_id": Target("link", "case that was changed", ("escalation id",), "cases"),
        "changed_at": Target("time", "when the change was made", ("created at", "modified at", "change date")),
        "field": Target("category", "which part of the case changed", ("field name", "changed field"), None, {
            "status": ("state",), "owner": ("assignee", "owner id")}),
        "old_value": Target("text", "value before the change", ("from", "previous value")),
        "new_value": Target("text", "value after the change", ("to",)),
        "changed_by": Target("text", "who made the change", ("author", "modified by", "user")),
    }),
    "agent_work": Table("staff work time", "one row per piece of work by a staff member, with the time it took", {
        "work_id": Target("id", "number of the work record", ("work item id",)),
        "agent_id": Target("text", "staff member who worked", ("agent", "user", "user id", "employee id", "staff id")),
        "accepted_at": Target("time", "when the work started", ("started at", "start time", "accepted")),
        "closed_at": Target("time", "when the work ended", ("ended at", "end time", "finished at")),
        "enquiry_id": Target("link", "request that was worked on", ("ticket", "ticket id", "ticket number", "inquiry id"), "enquiries"),
        "case_id": Target("link", "case that was worked on", ("escalation id",), "cases"),
        "active_seconds": Target("number", "seconds of active work", ("active time", "talk time")),
        "handle_seconds": Target("number", "seconds from start to end", ("handle time", "handling time")),
        "acw_seconds": Target("number", "seconds of work after the contact", ("after call work", "wrap up seconds")),
        "activity": Target("text", "what the work was", ("work type",)),
        "measurement_method": Target("category", "how the time was measured", (), None, {
            "logged": ("system log", "automatic"), "timed": ("stopwatch",), "estimated": ("estimate",)}),
    }),
    "agent_runs": Table("run of an AI agent", "one row per run of the AI agent, with the steps and tools it used", {
        "run_id": Target("id", "number of the AI run", ("trace id", "execution id")),
        "enquiry_id": Target("link", "request the AI handled", ("ticket", "ticket id", "ticket number", "inquiry id"), "enquiries"),
        "started_at": Target("time", "when the run started", ("start", "start time")),
        "ended_at": Target("time", "when the run ended", ("end", "end time", "finished at")),
        "steps": Target("steps", "list of steps the AI took", ("actions", "tool calls")),
        "agent_version": Target("text", "version of the AI", ("version", "model version", "bot version")),
        "response_text": Target("message", "text the AI wrote", ("reply", "output text")),
        "claimed_status": Target("text", "shipment status the AI stated"),
        "claimed_eta": Target("time", "arrival time the AI stated"),
        "self_reported_outcome": Target("text", "result the AI reported about itself", ("outcome",)),
        "handoff_flag": Target("true_false", "whether the AI passed the request to a person", ("handoff", "escalated", "handed off")),
        "tokens_in": Target("number", "input tokens used", ("prompt tokens", "input tokens")),
        "tokens_out": Target("number", "output tokens used", ("completion tokens", "output tokens")),
        "voice_seconds": Target("number", "seconds of speech", ("call seconds",)),
    }),
}
# Times that must follow each other in one record. A mix-up of two time columns shows here.
TIME_ORDER = {"shipments": ("planned_departure", "planned_arrival"), "cases": ("opened_at", "closed_at"),
              "agent_work": ("accepted_at", "closed_at"), "agent_runs": ("started_at", "ended_at")}
# Times at which something was really recorded, so none can be later than the export itself.
RECORDED = {"tracking_events": ("event_created_datetime",), "enquiries": ("received_at",), "responses": ("sent_at",),
            "messages": ("sent_at",), "cases": ("opened_at", "closed_at"), "case_history": ("changed_at",),
            "agent_work": ("accepted_at", "closed_at"), "agent_runs": ("started_at", "ended_at")}
