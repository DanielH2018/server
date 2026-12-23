"""Property tests for which Loki `probe.py loki-query` asks for a `service_name` selector."""

import string

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from diagnostics.probe_lib import core

_OPERATOR = st.sampled_from(["=", "=~", " = ", " =~ "])
_VALUE = st.text(alphabet=string.ascii_lowercase + string.digits + "-.*+|", max_size=20)


@given(operator=_OPERATOR, suffix=_VALUE)
@example(operator="=~", suffix=".*")
@example(operator="=", suffix="-desktop")
def test_a_name_that_starts_with_claude_code_goes_to_observability(operator, suffix):
    logql = f'{{service_name{operator}"claude-code{suffix}"}}'
    assert core.pick_loki_store(logql, None)[0] == "observability"
    with pytest.raises(core.UsageError):
        core.pick_loki_store(logql, "homelab")


@given(
    operator=_OPERATOR, value=_VALUE.filter(lambda v: not v.startswith("claude-code"))
)
@example(operator="=~", value=".+")
@example(operator="=", value="seed-claude-totp")
def test_any_other_name_stays_on_the_homelab_store(operator, value):
    logql = f'{{service_name{operator}"{value}"}}'
    assert core.pick_loki_store(logql, None) == ("homelab", None)
