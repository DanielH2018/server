"""crowdsec's off-cluster evidence channel agrees with itself across its three files.

The probe script (`hosts/components/crowdsec-probe/crowdsec-edge-probe.sh`) counts each answer by
status in node_exporter's textfile directory, and the verify Job
(`k8s/roles/crowdsec/files/crowdsec_verify.py`) queries `COUNTER` from Prometheus. A rename on one
side leaves the other's tests green, and the verify Job then fails on every revision with "no
probe answer". So this runs the real probe against a stub `curl` and reads its textfile back.
The Job also reads `up` for the scrape job that carries the counter, so Prometheus must scrape it.

Run: uv run pytest tests/services/crowdsec/test_crowdsec_edge_probe_contract.py
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

from _helpers import REPO
from diagnostics.probe_lib.pi_plane import (
    PROMETHEUS_TEMPLATE_PATH,
    declared_pi_job_names,
)
from lib.proc_testing import write_exec
from renderer.renderer_lib import host as host_mode

# `pythonpath` puts the role's files/ on sys.path.
import crowdsec_verify

PROBE = REPO / "hosts" / "components" / "crowdsec-probe" / "crowdsec-edge-probe.sh"


@pytest.fixture
def textfiles(tmp_path) -> Path:
    directory = tmp_path / "textfile"
    directory.mkdir()
    return directory


def _probe(textfiles: Path, code: str) -> subprocess.CompletedProcess[str]:
    """Runs the probe once with a stub `curl` answering `code`."""
    bin_dir = textfiles.parent / "bin"
    bin_dir.mkdir(exist_ok=True)
    write_exec(bin_dir / "curl", f"#!/bin/sh\nprintf '%s' '{code}'\n")
    return subprocess.run(
        ["bash", str(PROBE), "jellyfin.local.example", "10.0.0.240"],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "TEXTFILE_DIR": str(textfiles),
            "CROWDSEC_EDGE_PROBE_FILE": str(textfiles.parent / "probe.status"),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )


def _counts(textfiles: Path) -> dict[tuple[str, str], int]:
    """Each sample in the probe's textfile, by metric name and `status`."""
    text = (textfiles / "crowdsec-edge-probe.prom").read_text()
    return {
        (name, status): int(value)
        for name, status, value in re.findall(
            r'^(\w+)\{status="(\d+)"\} (\d+)$', text, re.M
        )
    }


def test_the_probe_counts_each_status_under_the_name_the_verify_job_queries(textfiles):
    for code in ("302", "403", "302", "000"):
        assert _probe(textfiles, code).returncode == 0
    counter = crowdsec_verify.COUNTER
    assert _counts(textfiles) == {
        (counter, "000"): 1,
        (counter, "302"): 2,
        (counter, "403"): 1,
    }


def test_prometheus_scrapes_the_job_the_verify_job_reads_its_channel_from():
    scraped = declared_pi_job_names(PROMETHEUS_TEMPLATE_PATH.read_text())
    [channel] = re.findall(r'job="([^"]+)"', crowdsec_verify.CHANNEL_UP)
    assert channel in scraped, "the Job waits out its grace and holds promotion"


def test_the_probe_leaves_one_textfile_that_node_exporter_can_read(textfiles):
    _probe(textfiles, "302")
    [written] = textfiles.iterdir()
    assert written.stat().st_mode & 0o777 == 0o644
    assert f"# TYPE {crowdsec_verify.COUNTER} counter\n" in written.read_text()


def test_the_probe_fails_when_it_cannot_write_its_counter(textfiles):
    textfiles.rmdir()
    assert _probe(textfiles, "302").returncode == 1


def test_the_packaged_unit_may_write_the_textfile_directory():
    """`ProtectSystem=strict` makes the directory read-only to the unit unless it is named."""
    package = host_mode.render_host("daniel-pi")
    unit = package.files["/usr/lib/systemd/system/homelab-crowdsec-probe.service"][0]
    assert "\nReadWritePaths=/var/lib/node-exporter-textfile\n" in unit.decode()
