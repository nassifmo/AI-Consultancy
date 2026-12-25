"""Derive the labels a CRM does not hold: what the customer asked and what each reply was for.

Fixed rules in English, French and Arabic. Each label keeps the exact words that decided it.
Text that matches no rule, or matches rules that disagree, returns no label and goes to review.
"""

from dataclasses import dataclass
import re

_FLAGS = re.IGNORECASE

# What a customer message is about. Documents and other requests are outside the shipment-status scope.
TOPICS = {
    "documents": re.compile(
        r"bills? of lading|\bB/?L\b(?!\s*(?:number|no\b|#|[A-Z]*\d))|\binvoices?\b|packing list|certificate"
        r"|customs (?:papers?|documents?|declaration|form)"
        r"|\bdocuments?\b|\bpaperwork\b|telex release|connaissement|\bfactures?\b|certificat|documents? douaniers?"
        r"|بوليصة|فاتورة|الفاتورة|شهادة|مستند|وثيق|وثائق", _FLAGS),
    "other": re.compile(
        r"\bcancel(?:l?ed|l?ing|lation)?\b|\brefund|\bquot(?:e|es|ation)\b|\brates?\b|\bpric(?:e|es|ing)\b|\bclaims?\b"
        r"|\bdamaged?\b|\bbroken\b|\bnew booking\b|\b(?:my|our|the) account\b|\bpassword\b"
        r"|\bannul|\brembours|\btarifs?\b|\bdevis\b|\bprix\b|\bendommag|\bcassée?\b|\bréclamation|\bnouvelle réservation|\bcompte\b"
        r"|إلغاء|استرداد|سعر|أسعار|تلف|تالف|متضرر|أضرار|حجز جديد|حسابي|حسابنا|مطالبة", _FLAGS),
    "delay": re.compile(
        r"\bdelay(?:s|ed|ing)?\b|\brunning late\b|\bis late\b|\blate\b(?! (?:afternoon|evening|morning))|\boverdue\b|\bbehind schedule\b"
        r"|\b(?:supposed|meant|due|scheduled|expected) to (?:arrive|be here|be delivered|reach)\b.{0,60}\b(?:last|yesterday|ago|but|still|already)\b"
        r"|\bshould have (?:arrived|been)\b|\bstill (?:nothing|not (?:arrived|here)|hasn['’]t|waiting)\b"
        r"|\b(?:eta|date|arrival|schedule)\b.{0,40}\b(?:changed|moved|moves|postponed|pushed|slipped)\b"
        r"|\bretard(?:ée?s?)?\b|\bdevait arriver\b|\baurait dû\b|\btoujours (?:rien|pas)\b|\bdate\b.{0,40}\b(?:changé|repoussée?|reportée?)\b"
        r"|تأخر|تأخير|متأخر|التأخير|تأخرت|لم تصل|لم يصل|(?:تغير|تغيير|تأجيل|تأجل).{0,30}(?:موعد|تاريخ|وصول)", _FLAGS),
    "status": re.compile(
        r"\bwhere(?:['’]s| is| are)?\b|\bstatus\b|\btrack(?:ing)?\b|\beta\b"
        r"|\bwhen\b.{0,60}\b(?:arriv|get|reach|dock|land|due|here|port|deliver|expect)"
        r"|\b(?:arrival|estimated) (?:date|time)\b"
        r"|\b(?:has|have|did|is)\b.{0,50}\b(?:arrived?|sailed|departed|discharged|unloaded|loaded|left)\b"
        r"|\b(?:confirm|know|advise|tell)\b.{0,60}\barriv|\blocation\b|\bwhereabouts\b|\bany (?:news|updates?)\b|\bupdate on\b|\bno news\b"
        r"|\boù\b|\bstatut\b|\bsuivi\b|\bposition\b|\bquand\b|\bdate d['’]arrivée\b|\bnouvelles\b|\bmise à jour\b|\best(?:-il|-elle)? (?:arrivée?|partie?)\b"
        r"|أين|متى|حالة|وضع|موعد (?:ال)?وصول|تتبع|هل وصل|موقع|تحديث", _FLAGS),
}
IN_SCOPE = ("delay", "status")

ASKS_REFERENCE = re.compile(
    r"\b(?:share|send|provide|give|confirm|need|what is)\b[^.!?]{0,60}\b(?:booking|container|b/l|bl|reference|tracking)\b"
    r"[^.!?]{0,25}(?:\bnumbers?\b|\bno\b|\breferences?\b|\?)"
    r"|\b(?:communiquer|fournir|envoyer|indiquer|donner)\b[^.!?]{0,60}\b(?:numéro|référence)"
    r"|(?:تزويدنا|إرسال|ارسال|مشاركة|تأكيد)[^.!?؟]{0,30}(?:رقم|المرجع)", _FLAGS)
CORRECTS = re.compile(
    r"\bdisregard\b|\bcorrection\b"
    r"|\b(?:our|my) (?:previous|earlier|last) (?:message|reply|email|answer)\b[^.!?]{0,40}\b(?:wrong|incorrect|mistake|error)"
    r"|\bapologi[sz]e\b[^.!?]{0,60}\b(?:wrong|incorrect)|\berreur dans notre\b|\bannule et remplace\b|تصحيح", _FLAGS)
ACKNOWLEDGES = re.compile(
    r"\b(?:have|has been) received your (?:message|request|email|enquiry)\b|\byour (?:request|message|email) has been received\b"
    r"|\bautomatic(?:ally generated)? (?:reply|message)\b|\bavons bien reçu\b|استلمنا رسالتك", _FLAGS)


@dataclass(frozen=True)
class Label:
    value: str | None
    quote: str | None
    reason: str


def classify_enquiry(text: str) -> Label:
    """Label a customer message as status, delay, documents or other, or return no label."""
    found = {topic: match for topic, pattern in TOPICS.items() if (match := pattern.search(text or ""))}
    inside = [topic for topic in IN_SCOPE if topic in found]
    outside = [topic for topic in found if topic not in IN_SCOPE]
    if inside and outside:
        # One message may hold two questions, or mention a delay while asking for a document.
        return Label(None, None, "topics_disagree:" + "+".join(sorted(found)))
    if not found:
        return Label(None, None, "no_rule_matched")
    if len(outside) > 1:
        # Both are out of scope, so the choice between them changes no result.
        return Label("other", found["other"][0], "rule")
    chosen = (inside or outside)[0]
    return Label(chosen, found[chosen][0], "rule")


def classify_reply(text: str, *, states_facts: bool, answered_before: bool, answered_by_ai: bool,
                   by_human: bool, open_case: bool) -> Label:
    """Label a sent reply from its words and its place in the conversation."""
    if answered_before and (match := CORRECTS.search(text)):
        return Label("correction", match[0], "rule")
    if not states_facts and (match := ASKS_REFERENCE.search(text)):
        return Label("clarification", match[0], "rule")
    if not states_facts and (match := ACKNOWLEDGES.search(text)):
        return Label("acknowledgement", match[0], "rule")
    if not answered_before:
        return Label("answer", None, "first_substantive_reply")
    if open_case:
        return Label("case_update", None, "sent_while_a_linked_case_was_open")
    if answered_by_ai and by_human and states_facts:
        # A person restated the shipment facts after an AI answer, without saying why.
        return Label("correction", None, "human_restated_facts_after_ai_answer")
    return Label("answer", None, "later_reply")
