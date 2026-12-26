"""What customers write about in container shipping: a description for the AI reader and words for the fixed rules."""

import re

from fields.base import Topic

_I = re.IGNORECASE

TOPICS = {
    "documents": Topic(
        "a document, invoice or customs paper, or a correction to one",
        re.compile(
        r"bills? of lading|\bB/?L\b(?!\s*(?:number|no\b|#|[A-Z]*\d))|\binvoices?\b|packing list|certificate"
        r"|customs (?:papers?|documents?|declaration|form)"
        r"|\bdocuments?\b|\bpaperwork\b|telex release|connaissement|\bfactures?\b|certificat|documents? douaniers?"
        r"|بوليصة|فاتورة|الفاتورة|شهادة|مستند|وثيق|وثائق", _I)),
    "other": Topic(
        "anything else, such as staff behaviour, damage, price, refund, booking or account",
        re.compile(
        r"\bcancel(?:l?ed|l?ing|lation)?\b|\brefund|\bquot(?:e|es|ation)\b|\brates?\b|\bpric(?:e|es|ing)\b|\bclaims?\b"
        r"|\bdamaged?\b|\bbroken\b|\bnew booking\b|\b(?:my|our|the) account\b|\bpassword\b"
        r"|\bannul|\brembours|\btarifs?\b|\bdevis\b|\bprix\b|\bendommag|\bcassée?\b|\bréclamation|\bnouvelle réservation|\bcompte\b"
        r"|إلغاء|استرداد|سعر|أسعار|تلف|تالف|متضرر|أضرار|حجز جديد|حسابي|حسابنا|مطالبة", _I)),
    "delay": Topic(
        "the shipment is late, missed its date or its date moved",
        re.compile(
        r"\bdelay(?:s|ed|ing)?\b|\brunning late\b|\bis late\b|\blate\b(?! (?:afternoon|evening|morning))|\boverdue\b|\bbehind schedule\b"
        r"|\b(?:supposed|meant|due|scheduled|expected) to (?:arrive|be here|be delivered|reach)\b.{0,60}\b(?:last|yesterday|ago|but|still|already)\b"
        r"|\bshould have (?:arrived|been)\b|\bstill (?:nothing|not (?:arrived|here)|hasn['’]t|waiting)\b"
        r"|\b(?:eta|date|arrival|schedule)\b.{0,40}\b(?:changed|moved|moves|postponed|pushed|slipped)\b"
        r"|\bretard(?:ée?s?)?\b|\bdevait arriver\b|\baurait dû\b|\btoujours (?:rien|pas)\b|\bdate\b.{0,40}\b(?:changé|repoussée?|reportée?)\b"
        r"|تأخر|تأخير|متأخر|التأخير|تأخرت|لم تصل|لم يصل|(?:تغير|تغيير|تأجيل|تأجل).{0,30}(?:موعد|تاريخ|وصول)", _I)),
    "status": Topic(
        "where the shipment is, whether a step has happened, or when it will arrive, with no complaint about lateness",
        re.compile(
        r"\bwhere(?:['’]s| is| are)?\b|\bstatus\b|\btrack(?:ing)?\b|\beta\b"
        r"|\bwhen\b.{0,60}\b(?:arriv|get|reach|dock|land|due|here|port|deliver|expect)"
        r"|\b(?:arrival|estimated) (?:date|time)\b"
        r"|\b(?:has|have|did|is)\b.{0,50}\b(?:arrived?|sailed|departed|discharged|unloaded|loaded|left)\b"
        r"|\b(?:confirm|know|advise|tell)\b.{0,60}\barriv|\blocation\b|\bwhereabouts\b|\bany (?:news|updates?)\b|\bupdate on\b|\bno news\b"
        r"|\boù\b|\bstatut\b|\bsuivi\b|\bposition\b|\bquand\b|\bdate d['’]arrivée\b|\bnouvelles\b|\bmise à jour\b|\best(?:-il|-elle)? (?:arrivée?|partie?)\b"
        r"|أين|متى|حالة|وضع|موعد (?:ال)?وصول|تتبع|هل وصل|موقع|تحديث", _I)),
}
