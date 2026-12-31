"""The `users:` and `lines:` keys: what the renderer accepts, and what reaches reconcile.

The shape matches `test_renderer_host_arms.py`, which holds the `activate:` and `ufw:` cases.
Reconcile's own parsers judge each manifest section, so the renderer cannot accept a value the
arm would refuse.

Run: uv run pytest scripts/renderer/tests/host/test_renderer_host_arms_state.py
"""

import json

import pytest
from test_renderer_host_arms import _render, _with
from test_renderer_host_manifest import _manifest, _reconcile

from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode
from renderer.renderer_lib.cluster import RenderRefused

CLAUDE = {
    "name": "claude",
    "uid": 1001,
    "gid": 1001,
    "home": "/home/claude",
    "shell": "/bin/bash",
    "comment": "Claude agent",
}
SYSCTL = {
    "path": "/etc/sysctl.conf",
    "line": "vm.swappiness=10",
    "regexp": r"^\s*vm\.swappiness\s*=",
}
ZSHENV = {
    "path": "/etc/zsh/zshenv",
    "block": "export HOMELAB=1",
    "marker": "# {mark} MANAGED",
}


# users


def test_users_reach_the_manifest_and_a_sysusers_file_and_reconcile_accepts_them(hosts):
    other = {**CLAUDE, "name": "bot", "uid": 1002, "gid": 1002, "comment": ""}

    package = _render(hosts, {"users": [other, CLAUDE]})
    manifest = _manifest(package)

    assert package.files["/usr/lib/sysusers.d/homelab.conf"][0].decode() == (
        "g claude 1001\n"
        'u claude 1001:1001 "Claude agent" /home/claude /bin/bash\n'
        "g bot 1002\n"
        'u bot 1002:1002 "-" /home/claude /bin/bash\n'
    )
    assert [u["name"] for u in manifest["users"]["users"]] == ["claude", "bot"]
    assert manifest["reconcilers"] == ["users"]
    assert _reconcile().users.valid(manifest["users"])


@pytest.mark.parametrize(
    "users",
    [
        pytest.param([{**CLAUDE, "uid": 0}], id="root-uid"),
        pytest.param([{**CLAUDE, "uid": "1001"}], id="string-uid"),
        pytest.param([{**CLAUDE, "gid": 0}], id="root-gid"),
        pytest.param([{k: v for k, v in CLAUDE.items() if k != "gid"}], id="no-gid"),
        pytest.param([{**CLAUDE, "name": "Claude"}], id="name"),
        pytest.param([{**CLAUDE, "home": "home/claude"}], id="relative-home"),
        pytest.param([{**CLAUDE, "shell": "/bin/ba sh"}], id="space-in-shell"),
        pytest.param([{**CLAUDE, "comment": 'a"b'}], id="quote"),
        pytest.param([{**CLAUDE, "extra": 1}], id="unknown-key"),
        pytest.param(
            [CLAUDE, {**CLAUDE, "name": "other", "gid": 1002}], id="duplicate-uid"
        ),
        pytest.param(
            [CLAUDE, {**CLAUDE, "name": "other", "uid": 1002}], id="duplicate-gid"
        ),
        pytest.param(
            [CLAUDE, {**CLAUDE, "uid": 1002, "gid": 1002}], id="duplicate-name"
        ),
    ],
)
def test_a_user_the_arm_would_refuse_fails_the_render(hosts, users):
    with pytest.raises(RenderRefused):
        _render(hosts, {"users": users})


# lines


def test_lines_render_with_the_host_context_and_their_activation_joins_the_manifest(
    hosts,
):
    edit = {**SYSCTL, "line": "vm.swappiness={{ swappiness }}", "activate": "sysctl"}
    root = hosts(
        {"components": ["c"]},
        {"c": {"defaults": {"swappiness": 10}, "lines": [edit, ZSHENV]}},
    )

    manifest = _manifest(host_mode.render_host("daniel-pi0", root))

    assert manifest["lines"]["edits"] == [SYSCTL, ZSHENV]
    assert manifest["activations"] == {"/etc/sysctl.conf": "sysctl"}
    assert manifest["reconcilers"] == ["lines"]
    reconcile = _reconcile()
    assert reconcile.lines.valid(manifest["lines"])
    assert reconcile.parse_manifest(json.dumps(manifest)).activations


@pytest.mark.parametrize(
    "edits",
    [
        pytest.param(
            [{**SYSCTL, "regexp": "nothing-matches"}], id="line-misses-its-regexp"
        ),
        pytest.param([{**SYSCTL, "regexp": "("}], id="regexp-does-not-compile"),
        pytest.param([{**SYSCTL, "mode": "9"}], id="mode"),
        pytest.param([{**SYSCTL, "path": "etc/sysctl.conf"}], id="relative-path"),
        pytest.param([{**SYSCTL, "path": "/etc/../sysctl.conf"}], id="climbing-path"),
        pytest.param([{**SYSCTL, "line": "a=1\nb=2", "regexp": "a="}], id="two-lines"),
        pytest.param([{**ZSHENV, "marker": "# MANAGED"}], id="marker-without-mark"),
        pytest.param(
            [{**ZSHENV, "block": "x=1\n# END MANAGED"}], id="body-holds-a-marker"
        ),
        pytest.param([{**SYSCTL, "block": "x"}], id="line-and-block"),
        pytest.param([{**SYSCTL, "extra": 1}], id="unknown-key"),
        pytest.param([{**SYSCTL, "activate": "restart:x.service"}], id="action"),
        pytest.param(
            [
                {**SYSCTL, "activate": "sysctl"},
                {**ZSHENV, "path": SYSCTL["path"], "activate": "reboot"},
            ],
            id="two-actions-for-one-path",
        ),
    ],
)
def test_an_edit_the_arm_would_refuse_fails_the_render(hosts, edits):
    with pytest.raises(RenderRefused):
        _render(hosts, {"lines": edits})


# Where the keys may appear


@pytest.mark.parametrize(
    "component",
    [
        pytest.param((_with(), {}), id="ufw"),
        pytest.param(({"users": [CLAUDE]}, {}), id="users"),
        pytest.param(({"lines": [SYSCTL]}, {}), id="lines"),
    ],
)
def test_a_shared_package_declares_no_arm_state(hosts, component):
    spec, sources = component
    root = hosts(
        {"components": ["c"]}, {"c": spec}, sources, where="packages/homelab-updater"
    )

    with pytest.raises(RenderRefused, match="declares no ufw, users or lines"):
        host_mode.render_package("homelab-updater", root)


def test_every_host_package_in_the_tree_renders_a_manifest_reconcile_accepts():
    hosts_root = REPO / "hosts"
    names = sorted(spec.parent.name for spec in hosts_root.glob("*/package.yml"))
    assert len(names) >= 2 and "daniel-pi0" in names

    for name in names:
        manifest = _manifest(host_mode.render_host(name))
        _reconcile().parse_manifest(json.dumps(manifest))
