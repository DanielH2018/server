"""Tests for scripts/validate/render_lib/package_files.py, the check of every file a host package ships.

Each fixture tree holds the real shared updater, so its render emits the named member the check
requires. The shell half's own rules are in `test_shell_lint.py`.

Run: uv run pytest scripts/validate/tests/renders/test_render_hosts.py
"""

import shutil

import pytest
from validate.render_lib import package_files as v

# A module-wide skip would also hide the fails-closed test (which needs no real binary) and every
# pure discovery/render test.
requires_systemd_analyze = pytest.mark.skipif(
    shutil.which("systemd-analyze") is None,
    reason="systemd-analyze not on PATH",
)


def _write_unit(tmp_path, name: str, body: str):
    path = tmp_path / name
    path.write_text(body)
    return path


SERVICE = "[Unit]\nDescription=test\n\n[Service]\nType=oneshot\n"
TIMER = "[Unit]\nDescription=test\n\n[Timer]\n"


@requires_systemd_analyze
@pytest.mark.parametrize(
    ("name", "body", "named"),
    [
        ("a.service", SERVICE + "ExecStart=/bin/true\nTypo=1\n", "a.service:7: "),
        (
            "a.service",
            SERVICE + "ExecStart=/bin/true\nMemoryMax=2GB\n",
            "a.service:7: ",
        ),
        ("a.service", SERVICE + "ExecStart=/bin/true\n[Servce]\n", "a.service:7: "),
        ("a.service", SERVICE, "Service has no ExecStart="),
        ("a@.service", SERVICE, "Service has no ExecStart="),
        ("a.timer", TIMER + "OnCalendar=not-a-calendar-spec\n", "a.timer:5: "),
    ],
    ids=[
        "unknown-key",
        "ignored-value",
        "unknown-section",
        "no-execstart",
        "template-with-no-execstart",
        "bad-oncalendar",
    ],
)
def test_a_unit_systemd_ignores_part_of_or_refuses_is_flagged(
    tmp_path, name, body, named
):
    err = v.systemd_verify(_write_unit(tmp_path, name, body), "systemd-analyze")
    assert err is not None and named in err


@requires_systemd_analyze
def test_systemd_verify_ignores_a_missing_execstart_binary(tmp_path):
    # systemd names the binary with no line number: the render host lacks what a host installs.
    unit = _write_unit(
        tmp_path,
        "notreal.service",
        "[Unit]\nDescription=test\n\n[Service]\nType=oneshot\n"
        "ExecStart=/usr/local/bin/notreal\n",
    )
    assert v.systemd_verify(unit, "systemd-analyze") is None


PI_DROPIN = "[Timer]\nOnBootSec=\nOnUnitActiveSec=\nOnCalendar=*-*-* 03:00:00\n"
# The renderer refuses a one-shot service that no timer retries and that names no rerun.
ONESHOT = (
    "[Unit]\nDescription=test\n\n[Service]\nType=oneshot\nX-HomelabRerun=yes\n"
    "ExecStart=/bin/true\n"
)
UNIT = "/usr/lib/systemd/system/homelab-fixture.service"
SCRIPT = "/usr/lib/homelab/fixture"
RULE = "/usr/share/polkit-1/rules.d/50-fixture.rules"
CONFIG = "/etc/fixture.yaml"
SLICE_DROPIN = "/usr/lib/systemd/system/user.slice.d/50-fixture.conf"
PATHS = {
    "unit": UNIT,
    "script": SCRIPT,
    "rule": RULE,
    "config": CONFIG,
    "slice_dropin": SLICE_DROPIN,
}


def _hosts_tree(tmp_path, dropin: str = PI_DROPIN, **shipped: str):
    """A hosts/ tree holding the real shared updater and a fixture daniel-pi0 package.

    The Pi package ships a drop-in over the shared `homelab-updater.timer`, as the real one does.
    `shipped` maps a kind in `PATHS` to the text of a template that a fixture component ships at
    the path of that kind.
    """
    root = tmp_path / "hosts"
    (root / "packages").mkdir(parents=True)
    (root / "components").mkdir()
    (root / "packages" / "homelab-updater").symlink_to(
        v.HOSTS / "packages" / "homelab-updater"
    )
    (root / "lib").symlink_to(v.HOSTS / "lib")
    (root / "keys").symlink_to(v.HOSTS / "keys")
    pi = root / "daniel-pi0"
    (pi / "units").mkdir(parents=True)
    (pi / "units" / "50-homelab.conf").write_text(dropin)
    spec = (
        "files:\n  - {src: units/50-homelab.conf, "
        "dst: /usr/lib/systemd/system/homelab-updater.timer.d/50-homelab.conf}\n"
    )
    if shipped:
        component = root / "components" / "fixture"
        (component / "templates").mkdir(parents=True)
        files = "files:\n"
        for kind, text in shipped.items():
            (component / "templates" / f"{kind}.j2").write_text(text)
            files += f"  - {{src: templates/{kind}.j2, dst: {PATHS[kind]}}}\n"
        (component / "component.yml").write_text(files)
        spec = "components: [fixture]\n" + spec
    (pi / "package.yml").write_text(spec)
    return root


def _failures(root, capsys, which=shutil.which) -> list[str]:
    """The `[FAIL]` lines of a run over `root`, as many as the run counts."""
    _, failures = v.run(lambda _line: None, root, which)
    lines = [line for line in capsys.readouterr().err.splitlines() if "[FAIL]" in line]
    assert len(lines) == failures
    return lines


@requires_systemd_analyze
def test_the_real_tree_is_clean(capsys):
    assert _failures(v.HOSTS, capsys) == []


@requires_systemd_analyze
def test_a_package_of_sound_files_is_clean(tmp_path, capsys):
    root = _hosts_tree(
        tmp_path,
        unit=ONESHOT,
        script='#!/bin/sh\necho "$1"\n',
        rule="polkit.addRule(function (action, subject) { return undefined; });\n",
        config="a: [1, 2]\n",
        slice_dropin="[Slice]\nMemoryHigh=80%\n",
    )
    assert _failures(root, capsys) == []


@requires_systemd_analyze
@pytest.mark.parametrize(
    ("kind", "text", "problem"),
    [
        pytest.param(
            "unit",
            ONESHOT + "SuccessExitStatuss=75\n",
            "hosts/daniel-pi0: homelab-fixture.service: systemd-analyze verify: ",
            id="unit-key-typo",
        ),
        pytest.param(
            "slice_dropin",
            "[Slice]\nMemoryHihg=80%\n",
            "hosts/daniel-pi0: user.slice: systemd-analyze verify: ",
            id="slice-dropin-key-typo",
        ),
        pytest.param(
            "script",
            "#!/bin/sh\necho $1\n",
            f"homelab-daniel-pi0: {SCRIPT}: shellcheck: ",
            id="script-unquoted",
        ),
        pytest.param(
            "config",
            "a: [1, 2\n",
            f"homelab-daniel-pi0: {CONFIG}: invalid YAML: ",
            id="broken-yaml",
        ),
        pytest.param(
            "config",
            "a: {{ a_name_nothing_defines }}\n",
            "hosts/: the host render failed: ",
            id="undefined-name",
        ),
    ],
)
def test_a_broken_template_is_flagged(tmp_path, capsys, kind, text, problem):
    (line, *more) = _failures(_hosts_tree(tmp_path, **{kind: text}), capsys)
    assert line.startswith(f"  [FAIL] {problem}")
    assert more == []


@requires_systemd_analyze
def test_a_polkit_rule_node_refuses_is_flagged(tmp_path, capsys):
    if shutil.which("node") is None:
        pytest.skip("node not on PATH")
    root = _hosts_tree(tmp_path, rule="polkit.addRule(function (action, subject) {\n);")
    (line,) = _failures(root, capsys)
    assert line.startswith(f"  [FAIL] homelab-daniel-pi0: {RULE}: node --check: ")


@requires_systemd_analyze
def test_a_polkit_rule_is_skipped_aloud_without_node(tmp_path, capsys):
    root = _hosts_tree(tmp_path, rule="polkit.addRule(;\n")
    _, failures = v.run(
        lambda _line: None,
        root,
        lambda name: None if name == "node" else shutil.which(name),
    )
    assert failures == 0
    assert f"[skip] homelab-daniel-pi0: {RULE}" in capsys.readouterr().out


@requires_systemd_analyze
def test_a_template_no_package_loads_is_flagged(tmp_path, capsys):
    root = _hosts_tree(tmp_path, unit=ONESHOT)
    (root / "components/fixture/templates/orphan.conf.j2").write_text("x\n")
    assert _failures(root, capsys) == [
        "  [FAIL] hosts/components/fixture/templates/orphan.conf.j2: "
        "no package render loads this template"
    ]


@pytest.mark.parametrize("missing", ["systemd-analyze", "shellcheck"])
def test_a_missing_tool_fails_the_run(tmp_path, capsys, missing):
    if missing != "systemd-analyze" and shutil.which("systemd-analyze") is None:
        pytest.skip("systemd-analyze not on PATH")
    root = _hosts_tree(tmp_path)
    failed = _failures(
        root, capsys, lambda name: None if name == missing else shutil.which(name)
    )
    assert failed and all(f"{missing} not found on PATH" in line for line in failed)


@requires_systemd_analyze
def test_a_typo_in_the_dropin_over_the_shared_timer_is_flagged(tmp_path, capsys):
    root = _hosts_tree(tmp_path, dropin="[Timer]\nRandomizedDelaySecc=5m\n")
    (line,) = _failures(root, capsys)
    assert "hosts/daniel-pi0: homelab-updater.timer" in line
    assert "50-homelab.conf:2: Unknown key" in line


@requires_systemd_analyze
def test_a_render_without_the_named_member_is_flagged(tmp_path, capsys):
    root = tmp_path / "hosts"
    (root / "packages").mkdir(parents=True)
    assert _failures(root, capsys) == [
        f"  [FAIL] hosts/: no render emitted {v.HOST_NAMED_MEMBER}"
    ]


def test_package_groups_render_every_shipped_unit_of_the_tree(tmp_path):
    """The named members: the shared updater's pair, and the Pi package's reconcile unit."""
    groups = dict(v.package_groups(v.HOSTS, tmp_path))
    shared = {unit for package in groups["shared"] for unit in package.units()}
    assert {"homelab-updater.service", "homelab-updater.timer"} <= shared
    pi = {unit for package in groups["daniel-pi0"] for unit in package.units()}
    assert "homelab-reconcile.service" in pi
