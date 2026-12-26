"""The derivation of the `k8s_autodeploy` denylist from each role's declaration.

renovate.json's no-automerge rule and the Renovate lander read this list, and a role absent
from it is eligible for automerge. So every test here that asserts a raise is asserting that a
broken repo state refuses a landing instead of widening what lands unattended.
"""

import os
from pathlib import Path

import pytest
from lib.k8s_roles import k8s_autodeploy_denylist


def _role(tmp_path: Path, name: str, body: str | None) -> Path:
    """Create a role dir under tmp_path, optionally with a defaults/main.yml."""
    role = tmp_path / name
    role.mkdir(parents=True)
    if body is not None:
        defaults = role / "defaults"
        defaults.mkdir()
        (defaults / "main.yml").write_text(body)
    return role


_OK = 'k8s_autodeploy: false\nk8s_autodeploy_reason: "because"\n'
_OK_TRUE = 'k8s_autodeploy: true\nk8s_autodeploy_reason: "stateless, gated, probed"\n'


def test_returns_only_the_roles_declaring_false(tmp_path: Path) -> None:
    _role(tmp_path, "denied-one", _OK)
    _role(tmp_path, "denied-two", _OK)
    _role(tmp_path, "allowed", _OK_TRUE)
    assert k8s_autodeploy_denylist(str(tmp_path)) == ["denied-one", "denied-two"]


def test_a_directory_holding_only_pycache_is_not_a_role(tmp_path: Path) -> None:
    """A retired role's gitignored `__pycache__/` must not read as an undeclared role.

    The fast-forward that retires a role removes its tracked files; a `__pycache__/` left by
    a pytest run in the primary checkout keeps the directory itself alive. Reading that shell
    as a role would raise, which refuses every Renovate landing.
    """
    _role(tmp_path, "denied", _OK)
    ghost = _role(tmp_path, "retired", None)
    pycache = ghost / "files" / "__pycache__"
    pycache.mkdir(parents=True)
    (pycache / "check.cpython-312.pyc").write_bytes(b"\x00")
    assert k8s_autodeploy_denylist(str(tmp_path)) == ["denied"]


def test_a_directory_holding_a_real_file_is_still_a_role(tmp_path: Path) -> None:
    """The other half of the pair: only an all-debris directory is skipped.

    A role that carries any tracked file still has to declare a stance, so the skip above
    cannot widen what may land unattended.
    """
    _role(tmp_path, "denied", _OK)
    undeclared = _role(tmp_path, "half-retired", None)
    pycache = undeclared / "files" / "__pycache__"
    pycache.mkdir(parents=True)
    (pycache / "check.cpython-312.pyc").write_bytes(b"\x00")
    (undeclared / "files" / "check.py").write_text("x = 1\n")
    with pytest.raises(ValueError, match=r"half-retired.*has no defaults/main\.yml"):
        k8s_autodeploy_denylist(str(tmp_path))


def test_a_role_with_no_defaults_file_raises(tmp_path: Path) -> None:
    _role(tmp_path, "denied", _OK)
    _role(tmp_path, "undeclared", None)
    with pytest.raises(ValueError, match=r"undeclared.*has no defaults/main\.yml"):
        k8s_autodeploy_denylist(str(tmp_path))


@pytest.mark.parametrize(
    ("defaults", "message"),
    [
        pytest.param("other: 1\n", r"broken.*does not set", id="no-declaration"),
        pytest.param(
            'k8s_autodeploy: "false"\nk8s_autodeploy_reason: "x"\n',
            r"broken.*not a boolean",
            id="a-string-for-the-boolean",
        ),
        pytest.param(
            'k8s_autodeploy: false\nk8s_autodeploy_reason: "   "\n',
            r"broken.*but no",
            id="a-blank-reason",
        ),
        pytest.param(
            "k8s_autodeploy: false\n  bad: [indent\n",
            r"cannot read.*broken",
            id="unparseable-yaml",
        ),
    ],
)
def test_a_role_without_a_usable_declaration_raises(
    tmp_path: Path, defaults: str, message: str
) -> None:
    _role(tmp_path, "denied", _OK)
    _role(tmp_path, "broken", defaults)
    with pytest.raises(ValueError, match=message):
        k8s_autodeploy_denylist(str(tmp_path))


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a mode-000 file")
def test_permission_denied_raises(tmp_path: Path) -> None:
    _role(tmp_path, "denied", _OK)
    role = _role(tmp_path, "locked", _OK)
    defaults_file = role / "defaults" / "main.yml"
    defaults_file.chmod(0o000)
    try:
        with pytest.raises(ValueError, match=r"cannot read.*locked"):
            k8s_autodeploy_denylist(str(tmp_path))
    finally:
        defaults_file.chmod(0o644)


def test_a_dangling_symlink_raises(tmp_path: Path) -> None:
    _role(tmp_path, "denied", _OK)
    roles_dir = tmp_path
    (roles_dir / "ghost").symlink_to(roles_dir / "nonexistent-target")
    with pytest.raises(ValueError, match=r"ghost.*not a directory.*symlink"):
        k8s_autodeploy_denylist(str(tmp_path))


def test_an_empty_result_raises(tmp_path: Path) -> None:
    _role(tmp_path, "allowed", _OK_TRUE)
    with pytest.raises(ValueError, match="derived an EMPTY denylist"):
        k8s_autodeploy_denylist(str(tmp_path))


def test_the_real_repo_derives_a_plausible_denylist() -> None:
    """The live tree by property, with each settled ruling checked by name."""
    denied = k8s_autodeploy_denylist()
    assert denied == sorted(set(denied)), "duplicated or unsorted"
    always_denied = {
        # The ingress and auth planes, and the host a session works in.
        "traefik",
        "authelia",
        "code-server",
        # State coupled to something outside the volume, which a revert would desynchronise:
        # connected Obsidian clients, the media-data volume, the coordinator's own NVRAM.
        "livesync",
        "qbittorrent",
        "zigbee2mqtt",
        # A restart ends every playback, so a person picks the time.
        "jellyfin",
    }
    assert always_denied <= set(denied)
    promoted = {
        "freshrss",
        "home-assistant",
        "prowlarr",
        "radarr",
        "sonarr",
        "speedtest",
    }
    assert not promoted & set(denied)
    # 36 measured (uv run python scripts/dev/k8s_autodeploy_counts.py). Two below catches a bulk
    # flip without an edit for every single-role promotion.
    assert len(denied) >= 34
