"""Guards on the etcd restore drill's schedule.

Only `--list-only` may be scheduled. It proves the off-box leg end to end: credentials, bucket,
folder, download, decompression. The FULL drill cannot pass on daniel-box; the script's header
names the five structural `k3s server --cluster-reset` failures. `cleanup()` sets KEEP=1 on any
non-zero exit and scratch dirs are swept only at +30 days, so a recurring failing full drill would
hold restored etcd databases and cluster-token copies in /var/tmp as a steady state.

Run: uv run pytest hosts/tests/k3s/test_etcd_restore_drill_cron.py
"""

import json
import re

import pytest

from renderer.renderer_lib import host as host_mode


VERDICT_CHECK = "etcd-restore-drill-list-only"
SERVICE = "/usr/lib/systemd/system/homelab-etcd-restore-drill.service"
TIMER = "homelab-etcd-restore-drill.timer"
SEED = "homelab-etcd-restore-drill-seed.service"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return host_mode.render_host("daniel-box")


def _service(package) -> str:
    body = package.files[SERVICE][0]
    return body.decode() if isinstance(body, bytes) else body


def _exec_start(package) -> str:
    return next(
        line for line in _service(package).splitlines() if line.startswith("ExecStart=")
    )


def test_the_root_unit_runs_the_packaged_script(package) -> None:
    runs = re.findall(r"/usr/lib/homelab/\S+", _exec_start(package))
    assert set(runs) == {"/usr/lib/homelab/etcd-restore-drill"} <= package.files.keys()
    assert "Environment=ETCD_DRILL_CHECKOUT=/home/" in _service(package)
    assert "\nUser=" not in _service(package), (
        "the drill reads /etc/rancher/k3s/etcd-s3.env (0600 root) and the k3s server token; "
        "the read-only ServiceAccount cannot see either"
    )
    manifest = package.files["/usr/lib/homelab/manifest.json"][0]
    assert {TIMER, SEED} <= set(json.loads(manifest)["enable_links"])


def test_only_the_list_only_mode_is_scheduled(package) -> None:
    job = _exec_start(package)
    assert "--list-only" in job
    for banned in ("--full", "--keep"):
        assert banned not in job, f"{banned} leaves restored etcd databases in /var/tmp"


def _exec_stop_post(package) -> str:
    [line] = [
        line
        for line in _service(package).splitlines()
        if line.startswith("ExecStopPost=")
    ]
    return line


def test_the_verdict_deadline_spans_one_weekly_run_and_no_more(package) -> None:
    """The textfile's deadline is the weekly cadence plus slack, never a second missed run."""
    [deadline] = re.findall(
        rf'write_check_textfile {VERDICT_CHECK} \S+ "\$\(date \+%%s\)" (\d+)',
        _exec_stop_post(package),
    )
    week_s = 7 * 86400
    assert week_s < int(deadline) < 2 * week_s, (
        f"deadline {deadline}s: under a week pages every healthy gap, and two weeks or more "
        "lets a missed Monday read green"
    )
