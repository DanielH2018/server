"""`sensor.open_repairs_notices` counts the Repairs notices that nobody ignored.

Each fake notice carries the fields `issues()` returns in Home Assistant 2026.12.4.
"""

import pytest
from home_sim import FILES, load_yaml
from jinja_harness import render_template


def _state_template() -> str:
    [sensor] = [
        sensor
        for entry in load_yaml(FILES / "templates.yaml")
        for sensor in entry.get("sensor", [])
        if sensor["unique_id"] == "open_repairs_notices"
    ]
    return sensor["state"]


def _issues(*dismissed: str | None) -> dict[tuple[str, str], dict]:
    return {
        ("hue", str(n)): {
            "domain": "hue",
            "issue_id": str(n),
            "dismissed_version": version,
            "is_persistent": False,
        }
        for n, version in enumerate(dismissed)
    }


@pytest.mark.parametrize(
    ("dismissed", "count"),
    [((), "0"), (("2026.12.4",), "0"), ((None, "2026.11.1", None), "2")],
    ids=["no-notice", "only-an-ignored-one", "two-open-beside-an-ignored-one"],
)
def test_only_a_notice_nobody_ignored_is_counted(dismissed, count):
    issues = _issues(*dismissed)
    assert render_template(_state_template(), issues=lambda: issues) == count
