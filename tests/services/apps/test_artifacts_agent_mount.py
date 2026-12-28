"""The artifacts Deployment mounts the agent's tree and triage's report tree only when each is set.

A volume without a mount is dead weight, and a mount of a path that does not exist holds the
new pod in ContainerCreating.

Run: uv run pytest tests/services/apps/test_artifacts_agent_mount.py
"""

import pytest

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object

_AGENT_DIR = "/var/lib/claude/.claude/artifacts"


def _triage(enabled: bool) -> dict:
    return {"hosts": {"daniel-box": {"claude_code_triage_enabled": enabled}}}


@pytest.mark.parametrize(
    ("on", "off", "host_dir", "mount_path"),
    [
        pytest.param(
            {"artifacts_agent_dir": _AGENT_DIR},
            {"artifacts_agent_dir": ""},
            _AGENT_DIR,
            "/srv/artifacts/daniel-box-claude",
            id="agent-tree",
        ),
        pytest.param(
            _triage(True),
            _triage(False),
            "/var/lib/claude-triage-ctl/reports",
            "/srv/artifacts/daniel-box-claude-triage",
            id="triage-reports",
        ),
    ],
)
def test_a_host_tree_is_mounted_read_only_and_only_while_it_is_set(
    on: dict, off: dict, host_dir: str, mount_path: str
) -> None:
    def tree(overrides: dict) -> tuple[list[dict], list[dict]]:
        text = render_role_template("artifacts", "deployment.yaml", overrides)
        deployment: dict = as_object(yaml_fast.safe_load(text), "deployment.yaml")
        pod = deployment["spec"]["template"]["spec"]
        mounts = pod["containers"][0]["volumeMounts"]
        return (
            [
                v
                for v in pod["volumes"]
                if v.get("hostPath", {}).get("path") == host_dir
            ],
            [m for m in mounts if m["mountPath"] == mount_path],
        )

    [volume], [mount] = tree(on)
    # Directory, never DirectoryOrCreate: kubelet would create it root-owned in the agent's home.
    assert volume["hostPath"]["type"] == "Directory"
    assert mount["readOnly"] is True
    assert mount["name"] == volume["name"]
    assert tree(off) == ([], [])


def test_the_agent_tree_counts_down_and_the_triage_reports_do_not() -> None:
    """The agent user's sweep prunes its tree; no sweep prunes the report tree."""
    text = render_role_template(
        "artifacts",
        "deployment.yaml",
        {"artifacts_agent_dir": _AGENT_DIR, **_triage(True)},
    )
    deployment: dict = as_object(yaml_fast.safe_load(text), "deployment.yaml")
    [container] = deployment["spec"]["template"]["spec"]["containers"]
    [swept] = [
        e["value"] for e in container["env"] if e["name"] == "ARTIFACTS_SWEPT_HOSTS"
    ]
    assert "daniel-box-claude" in swept.split(",")
    assert "daniel-box-claude-triage" not in swept.split(",")
