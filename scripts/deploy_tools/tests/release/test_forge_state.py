"""`forge_state`'s parses: the commit a revision annotation names, and the variables listing.

`tests/services/monitor_bridge/test_monitor_bridge_mount_layout.py` imports the module in the
pod's layout, with the standard library alone beside it.

Run: uv run pytest scripts/deploy_tools/tests/release/test_forge_state.py
"""

import pytest

from deploy_tools import forge_state

SHA = "0123456789abcdef0123456789abcdef01234567"


def test_commit_of_reads_the_master_revision():
    annotations = {forge_state.REVISION_ANNOTATION: f"master@sha1:{SHA}"}
    assert forge_state.commit_of(annotations) == SHA


@pytest.mark.parametrize(
    "annotations",
    [
        None,
        {},
        {forge_state.REVISION_ANNOTATION: SHA},
        {forge_state.REVISION_ANNOTATION: f"master@sha1:{SHA[:12]}"},
        {forge_state.REVISION_ANNOTATION: f"feature@sha1:{SHA}"},
    ],
)
def test_commit_of_refuses_a_revision_of_another_form(annotations):
    with pytest.raises(ValueError, match=forge_state.REVISION_ANNOTATION):
        forge_state.commit_of(annotations)


def test_parse_variables_reads_each_value_and_when_it_was_written():
    body = {
        "total_count": 2,
        "variables": [
            {
                "name": "DEPLOY_HOLD",
                "value": " none\n",
                "updated_at": "2026-10-15T14:31:06Z",
            },
            {
                "name": "PROD_DIGEST",
                "value": "sha256:" + "a" * 64,
                "updated_at": "2026-10-15T14:31:07Z",
            },
        ],
    }
    found = forge_state.parse_variables(body)
    assert found["DEPLOY_HOLD"] == forge_state.Variable("none", 1792074666.0)
    assert found["PROD_DIGEST"].value == "sha256:" + "a" * 64


@pytest.mark.parametrize(
    ("value", "clear", "reason"),
    [
        (" none\n", True, None),
        ("abc123 failed=monitor-bridge", False, "abc123 failed=monitor-bridge"),
        ("", False, None),
        (None, False, None),
    ],
    ids=["none", "held", "empty", "absent"],
)
def test_parse_hold_reads_none_as_clear_and_only_a_reason_as_held(value, clear, reason):
    hold = forge_state.parse_hold(value)
    assert (hold.clear, hold.reason) == (clear, reason)


def test_variable_value_strips_what_gh_printed():
    assert forge_state.variable_value("DEPLOY_HOLD", 0, "none\n", "") == "none"


def test_variable_value_reads_gh_not_found_as_absent():
    stderr = "variable DEPLOY_HOLD was not found\n"
    assert forge_state.variable_value("DEPLOY_HOLD", 1, "", stderr) is None


def test_variable_value_raises_any_other_failure_with_its_stderr():
    with pytest.raises(forge_state.VariableReadError, match="HTTP 403"):
        forge_state.variable_value("DEPLOY_HOLD", 1, "", "HTTP 403: Forbidden\n")


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"variables": {"DEPLOY_HOLD": "none"}},
        {"variables": [{"value": "none", "updated_at": "2026-10-15T14:31:06Z"}]},
        {"variables": [{"name": "DEPLOY_HOLD", "value": "none"}]},
    ],
)
def test_parse_variables_refuses_a_body_that_is_not_a_listing(body):
    with pytest.raises(ValueError, match="variable"):
        forge_state.parse_variables(body)
