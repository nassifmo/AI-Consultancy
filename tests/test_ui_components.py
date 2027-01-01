"""Shared view selection, policy pair and evidence tables."""

from streamlit.testing.v1 import AppTest


def pair_app():
    import streamlit as st

    from ui_components import select_pair, select_view

    view = select_view()
    pairs = [("human_baseline", "agent_v1"), ("agent_v1", "agent_v2")]
    chosen = select_pair(pairs, lambda arm: arm, key_suffix=view)
    st.write(f"pair {chosen[0]}->{chosen[1]} in {view}")


def table_app():
    import streamlit as st

    from ui_components import evidence_table

    rows = [{"id": f"E{n}", "arm": "agent_v1" if n % 2 else "human_baseline", "note": f"row {n}"}
            for n in range(60)]
    evidence_table(rows, key="t", title="Records", filters=("arm",))
    evidence_table([], key="empty", title="Nothing", empty_reason="No invoices were supplied.")


def test_one_pair_selection_is_shared_across_views():
    app = AppTest.from_function(pair_app, default_timeout=30).run()
    app.selectbox(key="shared_policy_pair:Data readiness").select(("agent_v1", "agent_v2")).run()
    app.radio(key="main_view").set_value("Costs and settings").run()
    assert not app.exception
    assert any("pair agent_v1->agent_v2 in Costs and settings" in item.value for item in app.markdown)
    app.radio(key="main_view").set_value("Upgrade value").run()
    assert app.selectbox(key="shared_policy_pair:Upgrade value").value == ("agent_v1", "agent_v2")


def test_evidence_table_counts_distinguish_filters_from_missing_evidence():
    app = AppTest.from_function(table_app, default_timeout=30).run()
    assert not app.exception
    captions = [item.value for item in app.caption]
    assert "Showing 25 of 60 matching · 60 available" in captions
    assert "No invoices were supplied." in captions
    app.text_input(key="t:search").input("row 5").run()
    assert any(text.startswith("Showing 11 of 11 matching · 60 available") for text in (c.value for c in app.caption))
    app.text_input(key="t:search").input("no such row").run()
    assert any("No records match the current search or filters (60 available)." in c.value for c in app.caption)
    app.text_input(key="t:search").input("").run()
    app.multiselect(key="t:filter:arm").select("agent_v1").run()
    assert any(c.value.startswith("Showing 25 of 30 matching") for c in app.caption)
