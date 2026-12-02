"""Normalize provider billing fields before estimating reader and replay costs."""

from decimal import Decimal


MILLION = Decimal(1_000_000)
CACHE_WRITE_SHORT = Decimal("1.25")
CACHE_WRITE_LONG = Decimal("2")


def _count(value):
    return value if type(value) is int and value >= 0 else None


def normalize_usage(provider, raw):
    """Return canonical billed counts or None when billing is unaccountable."""
    if not isinstance(raw, dict):
        return None
    supplied_input = _count(raw.get("input_tokens"))
    output = _count(raw.get("output_tokens"))
    if supplied_input is None or output is None:
        return None
    reasoning = None
    if provider == "openai":
        details = raw.get("input_tokens_details", {})
        if not isinstance(details, dict):
            return None
        cached = _count(details.get("cached_tokens", 0))
        short_writes = _count(details.get("cache_write_tokens", 0))
        if cached is None or short_writes is None or cached + short_writes > supplied_input:
            return None
        long_writes = 0
        total = supplied_input
        uncached = total - cached - short_writes
        output_details = raw.get("output_tokens_details")
        if isinstance(output_details, dict):
            reasoning = _count(output_details.get("reasoning_tokens"))
            if reasoning is not None and reasoning > output:
                reasoning = None
    elif provider == "anthropic":
        cached = _count(raw.get("cache_read_input_tokens", 0))
        writes = _count(raw.get("cache_creation_input_tokens", 0))
        if cached is None or writes is None:
            return None
        details = raw.get("cache_creation")
        if details is None and not writes:
            short_writes = long_writes = 0
        elif isinstance(details, dict):
            short_writes = _count(details.get("ephemeral_5m_input_tokens", 0))
            long_writes = _count(details.get("ephemeral_1h_input_tokens", 0))
            if short_writes is None or long_writes is None or short_writes + long_writes != writes:
                return None
        elif details is None:
            # When an older endpoint omits the TTL split, keep the higher write rate
            # as an explicit estimation assumption.
            short_writes, long_writes = 0, writes
        else:
            return None
        uncached = supplied_input
        total = uncached + cached + writes
    else:
        return None
    return {
        "input_tokens": total, "uncached_input_tokens": uncached, "output_tokens": output,
        "cached_input_tokens": cached, "cache_creation_input_tokens": short_writes + long_writes,
        "cache_write_short_tokens": short_writes, "cache_write_long_tokens": long_writes,
        "cache_write_ttl_assumed": provider == "anthropic" and details is None and bool(long_writes),
        "reasoning_tokens": reasoning,
    }


def usage_cost(usage, input_rate, cached_rate, output_rate):
    """Estimate standard text costs. Reasoning tokens are included in billed output."""
    return (input_rate * (usage["uncached_input_tokens"] + CACHE_WRITE_SHORT * usage["cache_write_short_tokens"]
                          + CACHE_WRITE_LONG * usage["cache_write_long_tokens"])
            + cached_rate * usage["cached_input_tokens"] + output_rate * usage["output_tokens"]) / MILLION
