"""What the company's own words in its case records mean.

Every company names the steps of a case differently. The criteria document says which words mean that a case was
passed on, solved, or closed without a solution (``cases``). A word that nobody has explained stays unexplained:
the check stays open, and the word is named so that the company can answer.
"""

from dataclasses import dataclass

LISTS = ("passed_on", "solved", "not_solved")
OPEN_STATUSES = {"new", "escalated", "open", "pending_customer"}  # the words of our own export format


def key(word) -> str:
    """Capital letters and spaces around a word do not change what it means."""
    return word.strip().casefold() if isinstance(word, str) else ""


@dataclass(frozen=True)
class CaseWords:
    passed_on: frozenset = frozenset()
    solved: frozenset = frozenset()
    not_solved: frozenset = frozenset()

    @classmethod
    def of(cls, settings) -> "CaseWords":
        return cls(**{name: frozenset(map(key, words)) for name, words in (settings.get("case_words") or {}).items()})

    def ending(self, word) -> str | None:
        """How a case with this last status or closing code ended, or None if the company has not said."""
        return "solved" if key(word) in self.solved else "not_solved" if key(word) in self.not_solved else None

    def closes(self, status) -> bool:
        return key(status) == "closed" or self.ending(status) is not None

    def is_open(self, status) -> bool:
        """Any other status is an open one, once the company has named the words that end a case."""
        named = bool(self.solved or self.not_solved)
        return bool(key(status)) and not self.closes(status) and (key(status) in OPEN_STATUSES or named)


NO_WORDS = CaseWords()
