"""claude_config_render against a real git mirror, real staged files and the shipped overlays.

chezmoi is a stub that copies the template it is asked for, so the render tests check which
commit's template reaches the stage, not chezmoi's template language.
"""

import json
import os
import re
from pathlib import Path

import claude_config_render as cr
import claude_config_lock
import pytest
from _setup_render import render_component_text
from lib.estate import shared_vars
from lib.git_testing import commit, init_repo
from lib.proc_testing import write_exec

COMPONENTS = Path(__file__).resolve().parents[2]
RENDER = Path(__file__).parent / "fixtures/config-render/t2-1-settings.base.json"
OVERLAYS = {
    "triage.json": COMPONENTS / "claude-code/files/claude-triage-settings-overlay.json",
    "renovate.json": COMPONENTS / "renovate-agent/files/claude-settings-overlay.json",
}
COMMIT = "a" * 40
OTHER = "b" * 40
CHEZMOI_STUB = (
    'while [ $# -gt 0 ]; do case "$1" in --file) f=$2;; --output) o=$2;; esac; shift; done\n'
    'cp "$f" "$o"\n'
)


@pytest.fixture
def host(tmp_path):
    """A record, a stage holding the t2-1 render, the shipped overlays and an empty publish dir."""
    record = tmp_path / "verified.json"
    record.write_text(json.dumps({"tag": "t2-1", "commit": COMMIT}))
    overlays = tmp_path / "overlays"
    overlays.mkdir()
    for name, src in OVERLAYS.items():
        (overlays / name).write_text(src.read_text())
    stage = _stage(tmp_path / "stage", COMMIT)
    paths = {
        "record": record,
        "overlay_dir": overlays,
        "publish_dir": tmp_path / "published",
    }
    return stage, paths


def _stage(stage: Path, sha: str) -> Path:
    out = stage / "out"
    out.mkdir(parents=True)
    (out / "commit").write_text(sha + "\n")
    (out / "settings.base.json").write_text(RENDER.read_text())
    return stage


def _published(paths, name: str) -> dict:
    return json.loads((paths["publish_dir"] / "current" / name).read_text())


def test_each_session_gets_the_verified_denials_under_its_overlay_and_no_allow_rule(
    host,
):
    stage, paths = host
    staged = stage / "out" / "settings.base.json"
    render = json.loads(staged.read_text())
    render["permissions"]["deny"].append("Bash(sudo:*)")  # each overlay has it too
    staged.write_text(json.dumps(render))
    denied, auto = render["permissions"]["deny"], render["autoMode"]
    assert render["permissions"]["allow"] and auto.pop("allow")

    assert cr.publish(stage, **paths) == f"published {COMMIT[:12]} for renovate, triage"

    for name, source in OVERLAYS.items():
        overlay, published = json.loads(source.read_text()), _published(paths, name)
        own = overlay["permissions"].pop("deny")
        assert "Bash(sudo:*)" in own
        assert published["permissions"].pop("deny") == own + [
            rule for rule in denied if rule not in own
        ]
        assert published.pop("autoMode") == auto
        assert "allow" not in published["permissions"]
        assert published == overlay, "a key of the render came through"
    assert _published(paths, "source.json") == {"commit": COMMIT}


def test_only_the_verified_commit_is_rendered(tmp_path):
    """dotfiles#967 I7: a commit past the verified tag never reaches the stage."""
    origin = init_repo(tmp_path / "origin")
    template = "home/.chezmoitemplates/settings.base.json"
    verified = commit(
        origin,
        "verified",
        **{".chezmoiroot": "home\n", template: '{"tag": "verified"}'},
    )
    commit(origin, "past the tag", **{template: '{"tag": "unverified"}'})
    record = tmp_path / "verified.json"
    record.write_text(json.dumps({"commit": verified}))
    stage = tmp_path / "stage"
    stage.mkdir()

    rendered = cr.render(
        stage,
        record=record,
        mirror=origin / ".git",
        chezmoi=str(write_exec(tmp_path / "chezmoi", CHEZMOI_STUB)),
        config="/dev/null",
    )

    assert rendered == verified
    assert (stage / "out" / "settings.base.json").read_text() == '{"tag": "verified"}'
    assert sorted(p.name for p in (stage / "out").iterdir()) == sorted(cr.OUTPUTS)


def _link_render(stage: Path) -> None:
    target = stage.parent / "elsewhere.json"
    target.write_text((stage / "out" / "settings.base.json").read_text())
    (stage / "out" / "settings.base.json").unlink()
    (stage / "out" / "settings.base.json").symlink_to(target)


@pytest.mark.parametrize(
    ("tamper", "reason"),
    [
        (_link_render, "cannot open staged settings.base.json"),
        (
            lambda stage: (stage / "out" / "extra").write_text("x"),
            "staged output holds",
        ),
        (
            lambda stage: (stage / "out" / "commit").write_text(COMMIT + "\n"),
            "is not the verified",
        ),
        (
            lambda stage: (stage / "out" / "settings.base.json").write_text(
                json.dumps({"permissions": {"deny": ["Bash(sudo:*)"]}, "autoMode": {}})
            ),
            "the render lacks",
        ),
        (
            lambda stage: (stage / "out" / "settings.base.json").write_text("{}"),
            "the render lacks",
        ),
        (
            lambda stage: (stage / "out" / "settings.base.json").write_text(
                json.dumps(
                    {
                        "permissions": {"deny": []},
                        "autoMode": {k: [] for k in cr.AUTO_MODE_LISTS}
                        | {"classifyAllShell": True},
                    }
                )
            ),
            "permissions.deny is empty",
        ),
    ],
    ids=[
        "link",
        "extra-file",
        "foreign-commit",
        "no-auto-mode",
        "empty-render",
        "empty-deny",
    ],
)
def test_a_tampered_or_incomplete_stage_publishes_nothing(
    host, tmp_path, tamper, reason
):
    """The stage claims a newly verified commit, and the version published before it stays."""
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`claude-config-render`, T2's Claude Code config from the verified tag)
    stage, paths = host
    cr.publish(stage, **paths)
    before = _published(paths, "triage.json")
    paths["record"].write_text(json.dumps({"commit": OTHER}))
    newer = _stage(tmp_path / "newer", OTHER)
    tamper(newer)

    with pytest.raises(cr.Refused, match=reason):
        cr.publish(newer, **paths)

    assert _published(paths, "triage.json") == before
    assert _published(paths, "source.json") == {"commit": COMMIT}


def test_a_session_user_can_read_what_a_umask_0077_publish_writes(host):
    """The unit's UMask=0077 reaches the root publish; other session users must still read."""
    stage, paths = host
    previous = os.umask(0o077)
    try:
        cr.publish(stage, **paths)
    finally:
        os.umask(previous)

    root = paths["publish_dir"]
    version = (root / "current").resolve()
    for d in (root, root / "versions", version):
        assert d.stat().st_mode & 0o777 == 0o755, d
    for f in (root / "lock", *version.iterdir()):
        assert f.stat().st_mode & 0o777 == 0o644, f


def test_a_session_holding_the_config_defers_the_publish_and_keeps_its_file(
    host, tmp_path
):
    """Spec line 361: no swap and no prune while a session runs."""
    stage, paths = host
    cr.publish(stage, **paths)
    held = claude_config_lock.hold_settings(
        str(paths["publish_dir"] / "current" / "triage.json")
    )
    paths["record"].write_text(json.dumps({"commit": OTHER}))
    newer = _stage(tmp_path / "newer", OTHER)

    assert cr.publish(newer, **paths) == "deferred: a session holds the config"

    assert Path(held).is_file()
    assert _published(paths, "source.json") == {"commit": COMMIT}


def test_an_overlay_may_not_set_auto_mode(host):
    stage, paths = host
    (paths["overlay_dir"] / "triage.json").write_text(
        json.dumps({"autoMode": {"allow": ["*"]}})
    )

    with pytest.raises(cr.Refused, match="may not carry autoMode"):
        cr.publish(stage, **paths)


def _unit() -> str:
    unit = render_component_text(
        "claude-code", "../units/homelab-claude-config-render.service.j2"
    )
    return re.sub(r"\\\n\s*", " ", unit)


def _uninstalled_pins(unit: str) -> set[str]:
    """The interpreter pins a unit runs with `--python` and installs in no root ExecStartPre."""
    run = set(re.findall(r"^ExecStart\w*=.*--python (\S+)", unit, re.M))
    installed = set(
        re.findall(
            r"^ExecStartPre=\+.*uv python install -q --no-bin (\S+?)'?$", unit, re.M
        )
    )
    return run - installed


def test_the_unit_installs_the_interpreter_it_runs_as_root_before_the_sandboxed_render():
    """A pin bump must not fail the render until the mirror's next run (#12675)."""
    unit = _unit()
    assert _uninstalled_pins(unit) == set()
    (install,) = re.findall(r"^ExecStartPre=.*$", unit, re.M)
    assert install.startswith("ExecStartPre=+/bin/sh -c 'umask 022 && ")
    assert "UV_PYTHON_DOWNLOADS=automatic" in install
    # systemd applies PrivateNetwork to a `+` step too, so the step enters the host's network.
    assert "exec /usr/bin/nsenter --net=/proc/1/ns/net " in install
    assert "PrivateNetwork=yes" in unit


def test_a_unit_that_runs_a_pin_it_never_installs_is_flagged():
    stripped = re.sub(r"^ExecStartPre=.*\n", "", _unit(), flags=re.M)
    assert _uninstalled_pins(stripped) == {shared_vars()["host_python_version"]}


def test_the_publish_step_reads_no_file_from_the_render_users_home():
    """Root runs it, and the unit's HOME belongs to the render user."""
    (publish,) = re.findall(r"^ExecStartPost=\+.* publish$", _unit(), re.M)
    env = publish.split("/usr/lib/homelab/bin/uv")[0].split()
    assert {"HOME=/root", "PYTHONNOUSERSITE=1", "UV_NO_CONFIG=1"} <= set(env)
