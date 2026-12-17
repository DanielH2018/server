"""The Hypothesis profiles `tests/hypothesis_profiles.py` registers, and which one a run loads.

Run: uv run pytest tests/repo/suite/test_hypothesis_profiles.py
"""

import importlib
import sys
from types import SimpleNamespace

import hypothesis_profiles
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis_profiles import CI_EXAMPLES, FOUND_A_BUG_UNDER_SWEEP


def test_ci_replays_fixed_inputs_and_sweep_draws_fresh_ones_and_more_of_them():
    ci, sweep = settings.get_profile("ci"), settings.get_profile("sweep")

    assert (ci.derandomize, ci.database) == (True, None)
    assert sweep.derandomize is False
    assert sweep.max_examples > ci.max_examples


def _draw_count_under_sweep(request, module: str) -> int:
    previous = settings.get_current_profile_name()
    settings.load_profile("sweep")
    try:
        drawn = 0

        @given(st.integers())
        def property_test(value):
            nonlocal drawn
            drawn += 1

        rootpath = request.config.rootpath
        item = SimpleNamespace(path=rootpath / module, function=property_test)
        hypothesis_profiles.pytest_collection_modifyitems(
            SimpleNamespace(rootpath=rootpath), [item]
        )
        property_test()
        return drawn
    finally:
        settings.load_profile(previous)


def test_the_sweep_draws_ten_times_ci_only_in_a_module_it_found_a_bug_in(request):
    found = _draw_count_under_sweep(request, next(iter(FOUND_A_BUG_UNDER_SWEEP)))
    other = _draw_count_under_sweep(
        request, "scripts/lib/tests/test_other_properties.py"
    )

    assert found == 10 * CI_EXAMPLES
    assert other == 3 * CI_EXAMPLES


@pytest.mark.parametrize("module", sorted(FOUND_A_BUG_UNDER_SWEEP))
def test_each_module_the_sweep_found_a_bug_in_holds_property_tests(request, module):
    assert "@given(" in (request.config.rootpath / module).read_text()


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
