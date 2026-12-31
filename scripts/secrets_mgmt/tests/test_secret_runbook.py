"""The rotation runbook says how to change each secret that comes due.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secret_runbook.py
"""

import pytest

from lib.repo_paths import REPO
from secrets_mgmt.rotation_tools import DEFAULT_TIER_DAYS, load_registry

RUNBOOK = REPO / "docs/deploy/secret-rotation.md"


def _section(heading: str) -> str:
    _, found, rest = RUNBOOK.read_text().partition(f"\n{heading}")
    assert found, f"{RUNBOOK.name} has no heading {heading!r}"
    return rest.partition("\n## ")[0]


def _unnamed(names: list[str], section: str) -> list[str]:
    return sorted(name for name in names if f"`{name}`" not in section)


@pytest.mark.parametrize(
    ("section", "unnamed"),
    [("| `a_token`, `b_token` | land it |", []), ("| `a_token` |", ["b_token"])],
    ids=["all-named", "one-missing"],
)
def test_a_name_the_section_lacks_is_reported(section, unnamed):
    assert _unnamed(["a_token", "b_token"], section) == unnamed


@pytest.mark.parametrize(
    ("heading", "selects"),
    [
        (
            "## How to rotate each dated secret",
            lambda tier: bool(DEFAULT_TIER_DAYS[tier]),
        ),
        ("## `pinned`", lambda tier: tier == "pinned"),
    ],
    ids=["dated", "pinned"],
)
def test_the_runbook_names_every_secret_of_the_section(heading, selects):
    names = [n for n, e in load_registry().entries.items() if selects(e.tier)]
    assert "authelia_storage" in names
    assert _unnamed(names, _section(heading)) == []
