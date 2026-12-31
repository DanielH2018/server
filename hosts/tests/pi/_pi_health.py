#!/usr/bin/env python3
"""Render a daniel-pi0 heartbeat script and run it under bash against stubs.

Not a test module itself.

What breaks in these scripts is shell logic and line formatting, which no textual guard can see.
The render goes through `_shell_render`, so what runs here is what the shellcheck gate lints. Only
absolute paths are repointed at temp files. A run's verdict is read back from the textfile and the
health log line it writes.

The scripts are the `pi-heartbeats` host component's (H3.8b), and `COMPONENT_DEFAULTS` is its
`component.yml` `defaults:` map.
"""

import re
from pathlib import Path

from _helpers import REPO, load_yaml
from lib.json_types import as_object
from _shell_render import render_shell_script
from lib.proc_testing import fake_bin, write_exec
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


def run_script(
    name: str,
    tmp_path: Path,
    repoint: dict[str, Path] | None = None,
    jinja_vars: dict | None = None,
    env: dict[str, str] | None = None,
    **stubs: str,
) -> tuple[dict[str, float], str]:
    """Run a heartbeat script against `stubs`; return its textfile series and its health log.

    `repoint` maps an absolute path the script names to its stand-in.
    """
    script, log = render(name, tmp_path, jinja_vars)
    body = script.read_text()
    for literal, stand_in in (repoint or {}).items():
        assert literal in body, f"{name}.sh.j2 no longer references {literal}"
        body = body.replace(literal, str(stand_in))
    script.write_text(body)
    textfiles = tmp_path / "textfile"
    textfiles.mkdir(exist_ok=True)
    launch(
        ["bash", str(script)],
        check=True,
        stub_bin=fake_bin(tmp_path / "bin", **stubs),
        env={
            "PATH": "/usr/bin:/bin",
            "TEXTFILE_DIR": str(textfiles),
            **(env or {}),
        },
    )
    return textfile(tmp_path, name), log.read_text() if log.exists() else ""


def run_sd_health(
    tmp_path: Path,
    counter: str,
    gz_state: Path | None = None,
    log_fstype: str = "tmpfs",
) -> tuple[str, str]:
    """Run pi-sd-health; return the (status, msg) it appended to the health log.

    `log_fstype` is what its findmnt probe reads for /var/log; `""` is no mount. `gz_state` is the
    daily rotated-log integrity verdict; without one an `up` verdict is seeded, since the real
    /var/lib path holds none here and the script would report `down`.
    """
    if gz_state is None:
        gz_state = tmp_path / "gz-integrity.state"
        gz_state.write_text("up\nseeded by the test harness\n")
    counter_file = tmp_path / "errors_count"
    counter_file.write_text(counter)
    _, log = run_script(
        "pi-sd-health",
        tmp_path,
        repoint={SD_COUNTER: counter_file},
        jinja_vars={GZ_STATE_VAR: str(gz_state)},
        env={"STUB_LOG_FSTYPE": log_fstype},
        findmnt=FINDMNT_STUB,
    )
    verdict = re.search(r": status=(up|down) ?(.*)$", log.splitlines()[-1])
    assert verdict, f"the health log's last line carries no verdict: {log!r}"
    return verdict[1], verdict[2]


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
