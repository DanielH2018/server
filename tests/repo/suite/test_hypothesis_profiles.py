"""The Hypothesis profiles `tests/hypothesis_profiles.py` registers, and which one a run loads.

Run: uv run pytest tests/repo/suite/test_hypothesis_profiles.py
"""

import importlib
import sys

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st


def test_ci_replays_fixed_inputs_and_sweep_draws_fresh_ones_and_more_of_them():
    ci, sweep = settings.get_profile("ci"), settings.get_profile("sweep")

    assert (ci.derandomize, ci.database) == (True, None)
    assert sweep.derandomize is False
    assert sweep.max_examples > ci.max_examples


def test_a_run_loads_the_profile_its_flag_names_and_ci_without_one(request):
    named = request.config.getoption("hypothesis_profile")

    assert settings.get_current_profile_name() == (named or "ci")


def test_ci_draws_the_same_inputs_whatever_local_modules_the_session_loaded(
    tmp_path, monkeypatch
):
    if settings.get_current_profile_name() != "ci":
        pytest.skip("only the ci profile draws fixed inputs")

    def draws() -> list[int]:
        drawn: list[int] = []

        @given(st.integers())
        def record(value):
            drawn.append(value)

        record()
        return drawn

    before = draws()
    (tmp_path / "planted_constants.py").write_text(
        "\n".join(f"C{n} = {n * 7919 + 104729}" for n in range(200)) + "\n"
    )
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.delitem(sys.modules, "planted_constants", raising=False)
    importlib.import_module("planted_constants")

    assert draws() == before
