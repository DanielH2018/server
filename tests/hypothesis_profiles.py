"""The Hypothesis profiles every property test runs under, loaded as a plugin from `addopts`.

`ci` is the default. It fixes the seed, keeps no example database, and draws no constants from
the repo's own modules. Hypothesis mixes a constant from every loaded local module into its
draws, so without that last step a test's inputs depend on which other modules its session
imported first: its CI shard, its xdist worker, or a lone local run. With it, a test draws the
same inputs wherever it runs, and a red pull request reproduces alone. That also means it draws
the same inputs every run, so it finds nothing new once a property has passed.

`sweep` draws fresh inputs and three times as many, local constants included. A module in
`FOUND_A_BUG_UNDER_SWEEP` draws ten times as many, because the sweep's draw has already found a
bug there. The nightly `.github/workflows/pytest-sweep.yml` selects the profile with
`--hypothesis-profile=sweep`. A failure there prints a `@reproduce_failure` blob: pin the
failing input as an `@example` on the test, and `ci` draws it on every run. When the sweep
finds a bug in a module this file does not list, add the module with the issue that records it.

A test module states neither a seed policy nor an example count of its own. The
`property-tests-take-their-settings-from-the-profile` row of
`scripts/tests/test_census_rows_test_modules.py` refuses a `derandomize=` outside this file.

Run: uv run pytest --hypothesis-profile=sweep <path>
"""

from hypothesis import settings
from hypothesis.internal.conjecture import providers
from hypothesis.internal.constants_ast import Constants

CI_EXAMPLES = 300
SWEEP_EXAMPLES = 3 * CI_EXAMPLES
FOUND_A_BUG_EXAMPLES = 10 * CI_EXAMPLES

# DECIDED: the sweep draws 3 times the `ci` count, and only a module the sweep found a bug in
# keeps 10 times. The operator ruled this on 2026-12-17 (#12168): 10 times everywhere added
# about 15 minutes a night. test_land_outcome_properties found #11638, a lone surrogate that
# crashed the verdict-file write.
FOUND_A_BUG_UNDER_SWEEP = frozenset(
    {"scripts/deploy_tools/tests/land/test_land_outcome_properties.py"}
)

settings.register_profile(
    "ci", derandomize=True, database=None, deadline=None, max_examples=CI_EXAMPLES
)
settings.register_profile(
    "sweep",
    derandomize=False,
    database=None,
    deadline=None,
    max_examples=SWEEP_EXAMPLES,
    print_blob=True,
)
settings.load_profile("ci")

_scan_local_constants = providers._get_local_constants
_NO_CONSTANTS = Constants()


def _local_constants_outside_ci() -> Constants:
    if settings.get_current_profile_name() == "ci":
        return _NO_CONSTANTS
    return _scan_local_constants()


# DECIDED: `ci` gives up Hypothesis's local-constant inputs so its draws do not depend on the
# session's module set; `sweep` keeps them. Hypothesis has no setting for this, and reading the
# attribute above fails at load if an upgrade renames it.
providers._get_local_constants = _local_constants_outside_ci  # ty: ignore[invalid-assignment]


def pytest_collection_modifyitems(config, items) -> None:
    if settings.get_current_profile_name() != "sweep":
        return
    for item in items:
        test = getattr(item, "function", None)
        if test is None or not getattr(test, "is_hypothesis_test", False):
            continue
        if item.path.relative_to(config.rootpath).as_posix() in FOUND_A_BUG_UNDER_SWEEP:
            test._hypothesis_internal_use_settings = settings(
                test._hypothesis_internal_use_settings,
                max_examples=FOUND_A_BUG_EXAMPLES,
            )
