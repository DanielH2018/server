"""The Hypothesis profiles every property test runs under, loaded as a plugin from `addopts`.

`ci` is the default. It fixes the seed, keeps no example database, and draws no constants from
the repo's own modules. Hypothesis mixes a constant from every loaded local module into its
draws, so without that last step a test's inputs depend on which other modules its session
imported first: its CI shard, its xdist worker, or a lone local run. With it, a test draws the
same inputs wherever it runs, and a red pull request reproduces alone. That also means it draws
the same inputs every run, so it finds nothing new once a property has passed.

`sweep` draws fresh inputs and ten times as many, local constants included. The nightly
`.github/workflows/pytest-sweep.yml` selects it with `--hypothesis-profile=sweep`. A failure
there prints a `@reproduce_failure` blob: pin the failing input as an `@example` on the test,
and `ci` draws it on every run.

A test module states neither a seed policy nor an example count of its own. The
`property-tests-take-their-settings-from-the-profile` row of
`scripts/tests/test_census_rows_test_modules.py` refuses a `derandomize=` outside this file.

Run: uv run pytest --hypothesis-profile=sweep <path>
"""

from hypothesis import settings
from hypothesis.internal.conjecture import providers
from hypothesis.internal.constants_ast import Constants

CI_EXAMPLES = 300

settings.register_profile(
    "ci", derandomize=True, database=None, deadline=None, max_examples=CI_EXAMPLES
)
settings.register_profile(
    "sweep",
    derandomize=False,
    database=None,
    deadline=None,
    max_examples=10 * CI_EXAMPLES,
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
