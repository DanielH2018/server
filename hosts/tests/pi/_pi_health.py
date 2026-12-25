#!/usr/bin/env python3
"""Render a daniel-pi heartbeat script and run it under bash against stubs.

Not a test module itself.

These scripts are exercised for real rather than pattern-matched, because what breaks is
shell logic and line formatting, neither of which a textual guard can see. The render goes
through `_shell_render`, so what runs here cannot differ from what the shellcheck gate lints. Only two absolute paths are repointed at temp files -- the check library it sources,
and the health log it appends to. Every decision the script makes runs unmodified. The scripts
push nothing since M6 batch B5's Cutover-2, so the verdict a run reports is read back from the
health log line it appends.

The scripts are the `pi-heartbeats` host component's (H3.8b), and `COMPONENT_DEFAULTS` is its
`component.yml` `defaults:` map.
"""

import re

from _helpers import REPO, load_yaml
from lib.json_types import as_object
from _shell_render import render_shell_script
from lib.proc_testing import fake_bin, path_with, write_exec
from lib.proc_testing import run as launch
from validate.render_lib.shell import COMPONENTS


COMPONENT = COMPONENTS / "pi-heartbeats"
COMPONENT_DEFAULTS: dict = as_object(
    as_object(load_yaml(COMPONENT / "component.yml"), "component.yml")["defaults"],
    "component.yml defaults",
)
# The scripts source the package path; the test sources the role's file, so it needs neither the
# package nor an installed library.
REAL_CHECK_LIB = "/usr/lib/homelab/homelab-check-lib.sh"
ROLE_CHECK_LIB = (
    REPO / "hosts" / "components" / "check-lib" / "files" / "homelab-check-lib.sh"
)
REAL_LOG = "/var/log/pi-health/health.log"
# The real findmnt would read THIS host's mount table, where /var/log is no tmpfs; an empty value is
# no mount.
FINDMNT_STUB = """\
#!/usr/bin/env bash
[ -n "$STUB_LOG_FSTYPE" ] || exit 1
echo "$STUB_LOG_FSTYPE"
"""

SD_COUNTER = "/sys/fs/ext4/mmcblk0p2/errors_count"

GZ_STATE_VAR = "optimize_pi_gz_integrity_state_file"


def render(name, tmp_path, jinja_vars=None):
    """The real template, rendered through `_shell_render`, with its absolute paths repointed
    at temp files.

    Everything the templates read (domain, the ingress VIP, the gz-integrity defaults) comes from
    the context `validate/render_lib/shell.py` lints against. `jinja_vars` is laid on top, for a
    caller overriding any key by name -- the gz-integrity state-file path, most often.
    """
    body = render_shell_script(
        COMPONENTS.name, COMPONENT.name, f"{name}.sh.j2", overrides=jinja_vars or {}
    )

    for literal, label in (
        (REAL_CHECK_LIB, "check library"),
        (REAL_LOG, "health log"),
    ):
        assert literal in body, (
            f"{name}.sh.j2 no longer references {literal} ({label}) -- this harness's "
            "substitution hook is gone, so it is not exercising the real script any more"
        )

    log = tmp_path / "health.log"

    body = body.replace(REAL_CHECK_LIB, str(ROLE_CHECK_LIB)).replace(REAL_LOG, str(log))

    return write_exec(tmp_path / f"{name}.sh", body), log


def run(
    name,
    tmp_path,
    counter=None,
    jinja_vars=None,
    log_fstype="tmpfs",
):
    """Run a heartbeat script; return (status, msg, health_log_lines).

    `status` and `msg` are the verdict the script appended to the health log, which is also what
    the textfile's success value follows.

    `log_fstype` is what pi-sd-health's findmnt probe reads for /var/log; `""` is no mount.

    pi-sd-health also reads the daily rotated-log integrity verdict, so an `up` one is seeded in
    tmp_path unless the caller points the script at its own file through `jinja_vars`. Without
    the seed every run here would read the real /var/lib path, find nothing, and push `down`.
    """
    jinja_vars = dict(jinja_vars or {})
    if GZ_STATE_VAR not in jinja_vars:
        verdict = tmp_path / "gz-integrity.state"
        verdict.write_text("up\nseeded by the test harness\n")
        jinja_vars[GZ_STATE_VAR] = str(verdict)

    script, log = render(name, tmp_path, jinja_vars)

    if counter is not None:
        counter_file = tmp_path / "errors_count"
        counter_file.write_text(counter)
        script.write_text(script.read_text().replace(SD_COUNTER, str(counter_file)))

    bin_dir = fake_bin(
        tmp_path / "bin",
        findmnt=FINDMNT_STUB,
    )

    textfiles = tmp_path / "textfile"
    textfiles.mkdir(exist_ok=True)

    launch(
        ["bash", str(script)],
        check=True,
        env={
            "PATH": path_with(bin_dir, env={"PATH": "/usr/bin:/bin"}),
            "STUB_LOG_FSTYPE": log_fstype,
            "TEXTFILE_DIR": str(textfiles),
        },
    )

    lines = log.read_text().splitlines() if log.exists() else []
    verdict = re.search(r": status=(up|down) ?(.*)$", lines[-1])
    assert verdict, f"the health log's last line carries no verdict: {lines!r}"
    return verdict[1], verdict[2], lines


def textfile(tmp_path, name) -> dict[str, float]:
    """The homelab_check_* series a run wrote for `name`, by metric name; {} when it wrote none."""
    path = tmp_path / "textfile" / f"{name}.prom"
    if not path.exists():
        return {}
    series = {}
    for line in path.read_text().splitlines():
        if line.startswith("homelab_check_"):
            metric, value = line.split(" ", 1)
            series[metric.split("{", 1)[0]] = float(value)
    return series
