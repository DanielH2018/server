"""Tests for scripts/validate/render_lib/shell.py and the scripts/lib/ modules it composes.

This module keeps the validator machinery: template discovery, the render/lint/syntax passes,
the shellcheck batch attribution and `run`'s fail-closed behaviour. The rendered
longhorn-backup-health shim is tested in `test_backup_health_shim.py`.

Run: uv run pytest scripts/validate/tests/renders/test_render_shell.py
"""

import shutil

from lib.estate import host_vars
from lib.proc_testing import fake_bin
from validate.render_lib import shell as v
from validate.validate_lib import shell_lint as sl
from validate.validate_lib.shipped_render import render_shipped_text


def test_shellcheck_batch_attributes_findings_to_the_file_that_has_them(tmp_path):
    """One shellcheck process over many files must blame only the dirty one.

    The accept half is the clean file's absence from the result; the reject half is the dirty file's
    presence with its own finding — a batch that flagged everything or nothing would pass a test
    that only checked the return value's truthiness.
    """
    shellcheck_bin = shutil.which("shellcheck")
    assert shellcheck_bin
    clean = tmp_path / "clean.sh"
    clean.write_text('#!/bin/bash\nset -euo pipefail\necho "ok"\n')
    dirty = tmp_path / "dirty.sh"
    dirty.write_text(
        "#!/bin/bash\nfoo=$(ls)\necho $foo\n"
    )  # SC2086: unquoted expansion
    flagged = sl.shellcheck_batch([clean, dirty], shellcheck_bin)
    assert clean not in flagged, flagged
    assert dirty in flagged and "SC2086" in flagged[dirty], flagged


def test_shellcheck_batch_blames_every_file_when_it_cannot_attribute(tmp_path):
    """A shellcheck that exits non-zero without a parseable finding (a bad flag, a crash) must
    not read as a clean sweep."""
    a = tmp_path / "a.sh"
    a.write_text('#!/bin/bash\necho "a"\n')
    flagged = sl.shellcheck_batch([a], "false")  # `false`: exits 1, prints nothing
    assert a in flagged


def test_discover_templates_finds_the_known_set():
    # One member per root: a glob that lost a root would drop its scripts from the gate.
    names = {str(p.relative_to(v.REPO)) for p in v.discover_templates()}
    assert {
        "k8s/roles/longhorn-restore-drill/templates/longhorn-restore-drill.sh.j2",
        "hosts/components/pi-heartbeats/templates/pi-sd-health.sh.j2",
    } <= names


def test_run_fails_closed_when_shellcheck_missing():
    assert v.run(print, which=lambda _name: None) == (0, 1)


def test_run_counts_a_shellcheck_finding_and_names_its_template(tmp_path, capsys):
    finding = (
        'for last; do :; done\necho "$last:2:1: warning: a finding [SC2034]"\nexit 1\n'
    )
    tools = fake_bin(tmp_path, shellcheck="#!/bin/sh\n" + finding)
    templates = v.discover_templates()
    checked, failures = v.run(
        lambda _line: None, which=lambda _name: str(tools / "shellcheck")
    )
    assert (checked, failures) == (len(templates), 1)
    rel = templates[-1].relative_to(v.REPO)
    assert f"[FAIL] {rel}: shellcheck: 2:1: warning" in capsys.readouterr().err


def test_role_defaults_reach_the_render_context():
    # The threshold is the component's own default. The sync script is almost all a `{% for %}`
    # body, which StubUndefined would iterate empty.
    path = v.COMPONENTS / "claude-code" / "templates" / "sync-artifacts.sh.j2"
    ctx = v.template_context(path)
    assert ctx["claude_code_artifacts_sync_alert_after_failures"]
    assert ctx["artifacts_peer_sources"]
    assert "{{" not in render_shipped_text(path, ctx)


def test_component_defaults_and_host_reach_the_render_context():
    # A component has no role defaults file: its defaults are component.yml's `defaults:` map, and
    # its host is the one whose package lists it.
    path = v.COMPONENTS / "pi-heartbeats" / "templates" / "pi-sd-health.sh.j2"
    ctx = v.template_context(path)
    assert ctx["optimize_pi_gz_integrity_state_file"].startswith("/var/lib/")
    assert ctx["server_ip"] == host_vars("daniel-pi0")["server_ip"]


def test_check_template_flags_a_script_the_package_would_ship_broken(tmp_path):
    """The package drops the include's last newline, so the comment swallows the `fi`."""
    component = tmp_path / "widget"
    (component / "templates").mkdir(parents=True)
    (component / "component.yml").write_text("{}\n")
    (component / "templates" / "head.j2").write_text(
        "#!/bin/bash\nif true; then # head\n"
    )
    tpl = component / "templates" / "run.sh.j2"
    tpl.write_text("{% include 'templates/head.j2' %}echo ok; fi\n")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    err = v.check_template(tpl, {}, out_dir)
    assert err is not None and "bash -n" in err
