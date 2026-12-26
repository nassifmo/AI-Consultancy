"""Fixed wording rules for one message, in English, French and Arabic. No field words.

They are the second reader beside the AI: each finds the words that show something, or nothing.
What customers write about comes from the topics of the field setup.
"""

import re

_I = re.IGNORECASE

_QUESTION = r"(?<![^.!?\n؟])[^.!?\n؟]*[?؟]"  # a whole sentence; starting only at its beginning keeps it fast
_REQUEST = re.compile(
    _QUESTION
    + r"|\b(?:please|pls|plz|can (?:you|u|i|we|someone|anyone)|could (?:you|i|we|someone)|would you|let me know|tell me|help(?: me| us)?"
    r"|(?:i|we)(?: really| just)? (?:need|want|would like)|(?:i|we)['’]d like|(?:trying|tried) to)\b"
    r"|\b(?:no (?:one|body)|still (?:no|not|waiting|haven['’]t|hasn['’]t|nothing)|never (?:got|received|arrived|came|again)"
    r"|(?:is|are|was|does|did|do|has|have)(?:n['’]t| not) (?:work|respond|answer|help|receiv|been|get|arriv|here)\w*"
    r"|unable to|can['’]?t (?:get|find|log|check|access|use)|lost|broken|wrong|ruined|disappointed|unacceptable|ridiculous|terrible|horrible|awful|worst)\b"
    r"|\bmerci d(?:e\b|['’])|\b(?:pouvez-vous|pourriez-vous|veuillez|j['’]ai besoin|je (?:voudrais|souhaite)|toujours (?:rien|pas)|aucune nouvelle)\b"
    r"|من فضلك|الرجاء|يرجى|أريد|أحتاج|هل |لم (?:يصل|تصل|أستلم)", _I)

_PRIVATE = re.compile(
    r"\b(?:dm|dms|direct message|private message)\b|\bpm (?:us|me)\b|\b(?:via|by|a|in) pm\b|\b(?:email|e-mail|call|write to) us\b|\bgive us a call\b"
    r"|\b(?:message privé|en privé|par mp|appelez-nous|écrivez-nous)\b|رسالة خاصة|على الخاص|اتصل بنا", _I)
_ELSEWHERE = re.compile(
    r"\b(?:talk|speak|reach out|go|refer (?:them|this|it|you)) (?:to|with) (?:your|the|a|our)\b[^.!?\n]*"
    r"|\b(?:contact|ask|call|visit|check with) (?:your|the|our)\b[^.!?\n]*"
    r"|\b(?:contactez|adressez-vous à|voyez avec)\b[^.!?\n]*|(?:تواصل|اتصل) (?:مع|ب)[^.!?\n؟]*", _I)
_DETAILS = re.compile(
    _QUESTION
    + r"|\b(?:please|kindly|can you|could you)\s+(?:\w+\s+){0,2}?(?:share|send|provide|confirm|advise|tell|give|let us know)\b[^.!?\n]*"
    r"|\blet us know\b[^.!?\n]*|\b(?:merci de|merci d['’]|veuillez)\s*(?:nous )?(?:communiquer|fournir|envoyer|indiquer|préciser)\b[^.!?\n]*"
    r"|(?:يرجى|الرجاء) (?:تزويدنا|إرسال|مشاركة|تأكيد)[^.!?\n؟]*", _I)
_COURTESY = re.compile(
    r"(?:\W|\b(?:hi|hello|hey|oh|no|so|very|truly|really|we|we['’]re|we['’]d|i|i['’]m|am|are|is|sorry|apologi[sz]es?|apologi[sz]e|our|my|the|for|to|hear|see"
    r"|this|that|about|any|your|you|frustrations?|inconvenience|trouble|delays?|experience|thanks?|thank|and|reaching|out|patience|understand|appreciate|feedback"
    r"|sincerest?|sincerely|wait|with|us|flying|letting|know|sharing)\b)+", _I)
_AGAIN = re.compile(
    r"\b(?:still|again|once more|already (?:asked|told|sent|said|wrote)|asked (?:already|before|twice)|(?:second|third|2nd|3rd) time"
    r"|no (?:one|body) (?:has )?(?:answer|repl|respond|call)\w*|(?:didn['’]t|did not|doesn['’]t|does not) (?:answer|help|solve)"
    r"|toujours|encore|à nouveau|déjà (?:demandé|écrit))\b|مرة أخرى|ما زلت|لا يزال|سبق أن", _I)
_PROMISE = re.compile(
    r"\b(?:we|i|they|(?:our|the|a) (?:team|crew|agents?|colleagues?|driver|center|office)|someone)(?:['’]ll|\s+will|\s+(?:are|is) going to|['’]re going to|['’]m going to)"
    r"\b(?! be (?:open|closed|glad|happy|there|here|able)\b)[^.!?\n]*|\bwill (?:be in touch|follow up|contact you|get back|look into|pass (?:this|it|that))\b[^.!?\n]*"
    r"|\b(?:nous allons|nous (?:vous )?(?:\w+rons)|je vais|reviendrons)\b[^.!?\n]*|(?<!\w)(?:سنقوم|سوف|سنتواصل|سنرسل|سنبلغ)[^.!?\n؟]*", _I)


def _find(pattern, text):
    match = pattern.search(text)
    return match[0].strip() if match and match[0].strip() else None


def request_words(text: str) -> str | None:
    """Words that show a question, a request or a problem."""
    return _find(_REQUEST, text)


def only_references(text: str) -> bool:
    """Nothing but numbers or names such as a booking number: details, not a request."""
    words = re.sub(r"@\w+", " ", text).split()
    return bool(words) and all(re.search(r"\d", word) for word in words) and "?" not in text


def topic_words(text: str, topics) -> dict[str, str]:
    """Every topic whose words appear, with those words."""
    return {name: match[0] for name, topic in topics.items() if (match := topic.words.search(text))}


def moves_to_private(text: str) -> str | None:
    return _find(_PRIVATE, text)


def sends_elsewhere(text: str) -> str | None:
    return _find(_ELSEWHERE, text)


def asks_details(text: str) -> str | None:
    return _find(_DETAILS, text)


def only_courtesy(text: str) -> bool:
    """An apology or thanks and nothing else."""
    return bool(_COURTESY.fullmatch(text.strip()))


def again_words(text: str) -> str | None:
    """Words of someone who comes back to the same thing."""
    return _find(_AGAIN, text)


def promise_words(text: str) -> str | None:
    return _find(_PROMISE, text)
