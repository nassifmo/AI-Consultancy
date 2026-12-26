"""Field setups: everything the evaluator needs to know about one line of business.

The evaluator is a common core. It never contains the words, statuses or reference formats of a
field. An export names its field in ``export_metadata.json`` (``"field": "airline"``), and the core
asks that setup. Exports without the entry are shipping exports, the first field.

To add a field, create ``fields/<name>/__init__.py`` with a ``SETUP`` and list it in ``AVAILABLE``.
"""

from functools import lru_cache
from importlib import import_module

from .base import NEVER, Event, FieldSetup

AVAILABLE = ("shipping", "airline")
DEFAULT = "shipping"

__all__ = ["AVAILABLE", "DEFAULT", "NEVER", "Event", "FieldSetup", "get_field", "setup_for"]


@lru_cache(maxsize=None)
def _load(name: str) -> FieldSetup:
    return import_module(f"{__name__}.{name}").SETUP


def get_field(name: str | None = None) -> FieldSetup:
    """The setup of a known field. An unknown name is an error, never a silent default."""
    name = DEFAULT if name is None else name
    if name not in AVAILABLE:
        raise ValueError(f"Unknown field {name!r}. Available fields: {', '.join(AVAILABLE)}.")
    return _load(name)


def setup_for(data) -> FieldSetup:
    """The setup that an export declares in its metadata."""
    metadata = getattr(data, "metadata", None) or {}
    return get_field(metadata.get("field"))
