"""The line arm's two owning-package upgrade cases, without a container.

The cases replace a conffile with real dpkg, so they run only in CI's `host_packages` job, from
`validate_lib/conffile_case.py`. This holds the versions and texts the owning fixture is built
from, and the classifier that names dpkg's outcome.

Run: uv run pytest scripts/validate/tests/host_cases/test_conffile_case.py
"""

import pytest
from validate.validate_lib import host_fixtures as fx
from validate.validate_lib.conffile_case import (
    BASE,
    CHANGED,
    HELD_BACK,
    KEPT,
    LINE,
    UNCHANGED,
    outcome,
)
from validate.validate_lib.host_container import CaseFailed


def test_the_owning_fixture_has_an_unchanged_and_a_changed_upgrade_both_newer():
    # An upgrade that is not newer than the one before it is recorded as held back, and passes.
    assert fx.newer(UNCHANGED[0], BASE[0])
    assert fx.newer(CHANGED[0], UNCHANGED[0])
    assert UNCHANGED[1] == BASE[1] != CHANGED[1]
    # A line the package already ships would survive any upgrade, proving nothing.
    assert LINE not in BASE[1] + CHANGED[1]


def test_an_upgrade_that_left_the_line_is_recorded_as_kept_or_held_back():
    assert outcome("0.1", "0.2", "0.2", True) == KEPT
    assert outcome("0.1", "0.2", "0.1", True) == HELD_BACK


def test_an_upgrade_that_replaced_the_local_file_fails_the_case():
    # Neither outcome --force-confold allows; the next reconcile re-adds the line, so only this
    # check sees it.
    with pytest.raises(CaseFailed):
        outcome("0.1", "0.2", "0.2", False)


@pytest.mark.parametrize("after", ["", "0.3"])
def test_an_installed_version_that_is_neither_fails_the_case(after):
    with pytest.raises(CaseFailed):
        outcome("0.1", "0.2", after, True)
