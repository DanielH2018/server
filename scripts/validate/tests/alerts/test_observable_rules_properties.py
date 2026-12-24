"""`rule_test_parts.observable_rules` over recording rules that read one another.

A rule left out of a part writes no series, so one that a kept rule reads would change the
verdict in silence: a test that expects no alert would pass for want of the input.

Run: uv run pytest scripts/validate/tests/alerts/test_observable_rules_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from lib.json_types import JsonObject
from validate.validate_lib.rule_test_parts import observable_rules


@st.composite
def rule_graphs(draw):
    """Rules as (name, the names its expression reads), and the alerts a group checks."""
    size = draw(st.integers(1, 8))
    names = [f"r{i}:x:y" for i in range(size)]
    reads = [draw(st.sets(st.sampled_from(names), max_size=3)) for _ in names]
    alerts = draw(st.sets(st.integers(0, size - 1), min_size=1))
    return names, reads, alerts


@given(rule_graphs(), st.sampled_from([" + ", "\n  or\n", "+"]))
def test_no_kept_rule_reads_a_recording_that_was_left_out(graph, joiner):
    names, reads, alerts = graph
    rules = [
        {
            "alert" if i in alerts else "record": name,
            "expr": joiner.join(["up", *sorted(reads[i])]),
        }
        for i, name in enumerate(names)
    ]
    group: JsonObject = {"alert_rule_test": [{"alertname": names[i]} for i in alerts]}

    kept = observable_rules(group, rules)

    assert alerts <= kept
    recorded = {names[i]: i for i in range(len(names)) if i not in alerts}
    assert {recorded[n] for i in kept for n in reads[i] if n in recorded} <= kept


@given(rule_graphs())
def test_a_kept_recording_is_read_by_another_kept_rule(graph):
    names, reads, alerts = graph
    rules = [
        {
            "alert" if i in alerts else "record": name,
            "expr": " + ".join(["up", *sorted(reads[i])]),
        }
        for i, name in enumerate(names)
    ]
    group: JsonObject = {"alert_rule_test": [{"alertname": names[i]} for i in alerts]}

    kept = observable_rules(group, rules)

    read = {name for i in kept for name in reads[i]}
    assert {names[i] for i in kept - alerts} <= read
