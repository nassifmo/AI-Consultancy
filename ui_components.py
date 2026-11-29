"""Shared Streamlit building blocks: one selected view, one shared policy pair, and evidence tables.

Browsing (changing views, filters, pages or selected rows) only re-renders. None of these helpers
runs an analysis, calls a provider, saves a decision or changes a reviewer record.
"""

from __future__ import annotations

import math

import streamlit as st

VIEWS = ("Data readiness", "Comparison", "Operations and QA", "Upgrade value", "Enquiry evidence",
         "Costs and settings")
PAIR_KEY = "shared_policy_pair"
PAGE_SIZE = 25


def select_view():
    """Render a single-choice view selector; only the chosen view is rendered by the caller."""
    return st.radio("View", VIEWS, index=0, key="main_view", horizontal=True, label_visibility="collapsed")


def pair_label(pair, label):
    comparator, candidate = pair
    return f"{label(candidate)} vs {label(comparator)}"


def select_pair(pairs, label, *, key_suffix):
    """One policy-pair selection shared across Comparison, Costs and Upgrade value.

    Each view renders its own widget, but all of them read and write the same session value,
    so choosing a pair in one view selects it in the others.
    """
    pairs = [tuple(pair) for pair in pairs]
    if not pairs:
        return None
    current = st.session_state.get(PAIR_KEY)
    if current not in pairs:
        current = pairs[0]
    widget = f"{PAIR_KEY}:{key_suffix}"
    if st.session_state.get(widget) not in pairs or st.session_state.get(widget) != current:
        st.session_state[widget] = current

    def remember():
        st.session_state[PAIR_KEY] = st.session_state[widget]

    st.selectbox("Policy pair", pairs, format_func=lambda pair: pair_label(pair, label), key=widget,
                 on_change=remember)
    st.session_state[PAIR_KEY] = st.session_state[widget]
    return st.session_state[PAIR_KEY]


def evidence_table(rows, *, key, title=None, filters=(), empty_reason="No records were supplied for this section."):
    """Searchable, filterable, paginated table with row selection and explicit counts.

    Returns the selected row (or None). Counts distinguish "nothing supplied" from "nothing
    matches the current search or filter".
    """
    rows = list(rows or ())
    if title:
        st.write(f"**{title}** · {len(rows):,} available")
    if not rows:
        st.caption(empty_reason)
        return None
    columns = st.columns([2, *([1] * len(filters))]) if filters else [st.container()]
    query = columns[0].text_input("Search", key=f"{key}:search", placeholder="Search all columns")
    shown = rows
    if query:
        needle = query.casefold()
        shown = [row for row in shown if any(needle in str(value).casefold() for value in row.values())]
    for column, field in zip(columns[1:], filters):
        values = sorted({str(row.get(field)) for row in rows if row.get(field) not in (None, "")})
        picked = column.multiselect(field.replace("_", " ").capitalize(), values, key=f"{key}:filter:{field}")
        if picked:
            shown = [row for row in shown if str(row.get(field)) in picked]
    pages = max(1, math.ceil(len(shown) / PAGE_SIZE))
    page = 1
    if pages > 1:
        page = st.number_input("Page", min_value=1, max_value=pages, value=1, step=1, key=f"{key}:page")
    window = shown[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]
    if not shown:
        st.caption(f"No records match the current search or filters ({len(rows):,} available).")
        return None
    st.caption(f"Showing {len(window):,} of {len(shown):,} matching · {len(rows):,} available")
    event = st.dataframe(window, hide_index=True, key=f"{key}:table", on_select="rerun",
                         selection_mode="single-row")
    selected = getattr(getattr(event, "selection", None), "rows", None) or []
    return window[selected[0]] if selected else None


def calculation_and_evidence(summary, calculation=None, evidence=None):
    """A result summary line with optional Calculation and Evidence sections."""
    st.write(summary)
    if calculation:
        with st.expander("Calculation"):
            for line in calculation:
                st.text(line)
    if evidence:
        with st.expander("Evidence"):
            evidence()
