"""disk-health.sh writes its verdict to node_exporter's textfile collector and pings Healthchecks.io.

ADR-0026 records the producer metric contract: three `homelab_check_*` series in an atomic 0644
write. A boot-grace run writes nothing and pings nothing. The real template runs under bash with
the real check library, two of its functions overridden, and `df`, `curl` and `date` stubbed on
PATH, so neither the runner's uptime, its disk nor its clock decides a case.
"""

import re

from lib.proc_testing import fake_bin, run, write_exec
from _setup_render import COMPONENTS
from _shell_render import render_shell_script

TEMPLATE = ("components", "k3s-host-checks", "disk-health.sh.j2")
REAL_LIB = "/usr/lib/homelab/homelab-check-lib.sh"
PROM = "disk-health.prom"
# What the stub `date +%s` prints, so the timestamp assertion reads no live clock.
EPOCH = 1760000000

CHECK_LIB = COMPONENTS / "check-lib" / "files" / "homelab-check-lib.sh"
LIB_STUB = f"""\
source "{CHECK_LIB}"
boot_grace_active() {{ [[ "$BOOT_GRACE" == "1" ]]; }}
recheck_if_down() {{ :; }}
"""
PING_URL = "https://hc-ping.com/test-ping-key/daniel-box-disk-health"


def _df(used_pct: int) -> str:
    """A `df -P /` stub in the shape the real one prints: a header, then one filesystem line."""
    return (
        "echo 'Filesystem 1024-blocks Used Available Capacity Mounted on'\n"
        f"echo '/dev/mapper/vg-root 100000000 {used_pct}000000 50000000 {used_pct}% /'\n"
    )


def _run(tmp_path, used_pct=40, boot_grace=False, textfile_dir=None):
    """Run the rendered script once; return (textfile dir, every URL curl was given)."""
    body = render_shell_script(*TEMPLATE)
    assert REAL_LIB in body, f"{'/'.join(TEMPLATE)} no longer references {REAL_LIB}"

    lib = tmp_path / "homelab-check-lib.sh"
    lib.write_text(LIB_STUB)
    pinged = tmp_path / "pinged"
    pinged.write_text("")
    (tmp_path / "healthchecks_ping_key").write_text("test-ping-key")
    if textfile_dir is None:
        textfile_dir = tmp_path / "textfile"
        textfile_dir.mkdir(exist_ok=True)

    script = write_exec(
        tmp_path / "disk-health.sh",
        body.replace(REAL_LIB, str(lib)),
    )
    stubs = fake_bin(
        tmp_path / "bin",
        df=_df(used_pct),
        curl=f'for url; do :; done\necho "$url" >> "{pinged}"\n',
        date=f"echo {EPOCH}\n",
    )
    env = {
        "TEXTFILE_DIR": str(textfile_dir),
        "CREDENTIALS_DIRECTORY": str(tmp_path),
        "BOOT_GRACE": "1" if boot_grace else "0",
        "PATH": "/usr/bin:/bin",
    }
    run(["bash", str(script)], env=env, stub_bin=stubs, check=True)
    return textfile_dir, pinged.read_text().splitlines()


def _series(textfile_dir) -> dict[str, str]:
    """`name{labels}` -> value for every sample line in the written file."""
    lines = (textfile_dir / PROM).read_text().splitlines()
    return dict(line.rsplit(" ", 1) for line in lines if not line.startswith("#"))


def _rendered_deadline() -> str:
    match = re.search(r"^DEADLINE_S=(\d+)$", render_shell_script(*TEMPLATE), re.M)
    assert match, "disk-health.sh.j2 no longer renders a DEADLINE_S line"
    return match.group(1)


def test_an_up_run_writes_the_three_series_and_pings_success(tmp_path):
    textfile_dir, pings = _run(tmp_path, used_pct=40)

    series = _series(textfile_dir)
    assert series['homelab_check_success{check="disk-health"}'] == "1"
    stamp = int(series['homelab_check_last_run_timestamp_seconds{check="disk-health"}'])
    assert stamp == EPOCH
    assert (
        series['homelab_check_deadline_seconds{check="disk-health"}']
        == _rendered_deadline()
    )
    assert series['homelab_disk_root_used_ratio{check="disk-health"}'] == "0.40"
    assert pings == [PING_URL]


def test_a_down_run_writes_success_zero(tmp_path):
    textfile_dir, pings = _run(tmp_path, used_pct=90)
    assert _series(textfile_dir)['homelab_check_success{check="disk-health"}'] == "0"
    assert pings == [f"{PING_URL}/fail"]


def test_a_boot_grace_run_leaves_the_previous_file_byte_identical(tmp_path):
    textfile_dir = tmp_path / "textfile"
    textfile_dir.mkdir()
    previous = b'homelab_check_success{check="disk-health"} 0\n'
    (textfile_dir / PROM).write_bytes(previous)

    _, pings = _run(tmp_path, boot_grace=True, textfile_dir=textfile_dir)

    assert (textfile_dir / PROM).read_bytes() == previous
    # A ping for a run that did not happen would hold the off-site dead-man green.
    assert pings == []


def test_the_file_is_world_readable_and_no_temp_file_is_left(tmp_path):
    textfile_dir, _ = _run(tmp_path)
    assert sorted(p.name for p in textfile_dir.iterdir()) == [PROM]
    assert (textfile_dir / PROM).stat().st_mode & 0o777 == 0o644
