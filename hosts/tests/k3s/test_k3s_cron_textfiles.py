"""The k3s crons write their verdict to the node_exporter textfile.

The real template is rendered and run under bash with the real check library, so the file a case
reads is the file the collector would. Only the WAN and boot-grace probes, `uv` and `curl` are
stubs.
"""

import hashlib

import pytest
from _host_packages import installed_check_list
from _shell_render import render_shell_script
from lib.proc_testing import fake_bin, run, write_exec
from lib.repo_paths import REPO

CHECK_LIB = "/usr/lib/homelab/homelab-check-lib.sh"
REAL_CHECK_LIB = REPO / "hosts/components/check-lib/files/homelab-check-lib.sh"
UV = "/usr/bin/uv"
SHELL_PRODUCERS = {
    "longhorn-backup-health": "longhorn-backup-health.sh.j2",
    "etcd-snapshot-offbox": "etcd-token-drift.sh.j2",
}

# The real library, with the three things a runner's host decides pinned to what the case sets.
CHECK_LIB_STUB = f"""\
. {REAL_CHECK_LIB}
boot_grace_active() {{ [[ "${{BOOT_GRACE:-0}}" == "1" ]]; }}
wan_reachable() {{ [[ "${{WAN_UP:-1}}" == "1" ]]; }}
"""


PING = "https://hc-ping.com/ping-key/etcd-snapshot-offbox"


def _run(
    tmp_path,
    tag,
    overrides=None,
    stubs=None,
    env=None,
    uv_body="exit 0\n",
    host_paths=None,
):
    """Run the rendered producer once; return the textfile directory.

    `host_paths` maps a path the script names to the stand-in the case created.
    """
    body = render_shell_script(
        "components", "k3s-host-checks", SHELL_PRODUCERS[tag], overrides=overrides
    )
    check_lib = tmp_path / "check-lib.sh"
    check_lib.write_text(CHECK_LIB_STUB)
    uv = tmp_path / "uv"
    textfile_dir = tmp_path / "textfile"
    textfile_dir.mkdir()
    assert CHECK_LIB in body, f"{SHELL_PRODUCERS[tag]} no longer references {CHECK_LIB}"
    body = body.replace(CHECK_LIB, str(check_lib)).replace(UV, str(uv))
    for host_path, stand_in in (host_paths or {}).items():
        assert host_path in body, f"{SHELL_PRODUCERS[tag]} no longer reads {host_path}"
        body = body.replace(host_path, str(stand_in))
    script = write_exec(tmp_path / f"{tag}.sh", body)
    bin_dir = fake_bin(
        tmp_path / "bin",
        **{"curl": "exit 0\n", **(stubs or {})},
    )
    write_exec(uv, uv_body)
    result = run(
        ["bash", str(script)],
        env={
            "TEXTFILE_DIR": str(textfile_dir),
            "CHECK_LIST": installed_check_list(tmp_path),
            "PATH": "/usr/bin:/bin",
            **(env or {}),
        },
        stub_bin=bin_dir,
        check=True,
    )
    (tmp_path / "logged").write_text(result.stderr)
    return textfile_dir


def _series(textfile_dir, tag) -> dict[str, str]:
    lines = (textfile_dir / f"{tag}.prom").read_text().splitlines()
    return dict(line.rsplit(" ", 1) for line in lines if not line.startswith("#"))


def _token_drift(
    tmp_path, token: str | None, stamp: str | None
) -> tuple[str, str, str]:
    """Run etcd-token-drift.sh against a stand-in token and stamp.

    Returns:
        The textfile's success value, the logged text and the address of the off-site ping.
    """
    credentials = tmp_path / "credentials"
    credentials.mkdir()
    (credentials / "healthchecks_ping_key").write_text("ping-key")
    pinged = tmp_path / "pinged"
    token_file = tmp_path / "token"
    stamp_file = tmp_path / "etcd-token.sha256"
    if token is not None:
        token_file.write_text(token)
    if stamp is not None:
        stamp_file.write_text(stamp)
    textfile_dir = _run(
        tmp_path,
        "etcd-snapshot-offbox",
        host_paths={
            # Absent, so the two verdicts that need R2 read down and reach nothing.
            "/etc/rancher/k3s/etcd-s3.env": tmp_path / "no-etcd-s3.env",
            "/var/lib/rancher/k3s/server/token": token_file,
            "/var/lib/homelab/etcd-token.sha256": stamp_file,
        },
        env={"CREDENTIALS_DIRECTORY": str(credentials)},
        stubs={"curl": f"#!/bin/bash\nprintf '%s' \"${{@: -1}}\" >{pinged}\n"},
    )
    series = _series(textfile_dir, "etcd-snapshot-offbox")
    assert series['homelab_check_deadline_seconds{check="etcd-snapshot-offbox"}'] == (
        "90000"
    )
    success = series['homelab_check_success{check="etcd-snapshot-offbox"}']
    return success, (tmp_path / "logged").read_text(), pinged.read_text()


def test_a_matching_token_is_clean(tmp_path):
    token_hash = hashlib.sha256(b"token").hexdigest()
    success, logged, pinged = _token_drift(tmp_path, "token", token_hash + "\n")
    assert success == "1"
    assert pinged == PING
    assert "cluster token unchanged since stamped" in logged


@pytest.mark.parametrize(
    ("token", "stamp", "named"),
    [
        ("token", "0" * 64, "CLUSTER TOKEN ROTATED"),
        ("token", None, "cluster-token baseline missing"),
        (None, "0" * 64, "cluster-token drift UNVERIFIED"),
        ("token", "\n", "drift UNVERIFIED"),
    ],
)
def test_a_token_fault_is_flagged(tmp_path, token, stamp, named):
    success, logged, pinged = _token_drift(tmp_path, token, stamp)
    assert success == "0"
    assert pinged == f"{PING}/fail"
    assert named in logged


def _reader(status: str, causes: str = "", metrics: str = "") -> str:
    """A `uv` stub's body: the reader's one verdict line and the two files it fills."""
    return (
        "#!/bin/bash\n"
        f"printf '%s' '{causes}' >\"${{@: -2:1}}\"\n"
        f"printf '%s' '{metrics}' >\"${{@: -1}}\"\n"
        f"printf '{status}\\ta message\\n'\n"
    )


def test_a_reader_verdict_is_written_and_a_boot_grace_run_writes_nothing(tmp_path):
    reader = _reader("down")
    textfile_dir = _run(tmp_path, "longhorn-backup-health", uv_body=reader)
    series = _series(textfile_dir, "longhorn-backup-health")
    assert series['homelab_check_success{check="longhorn-backup-health"}'] == "0"
    assert series['homelab_check_deadline_seconds{check="longhorn-backup-health"}'] == (
        "1500"
    )

    skipped = tmp_path / "skipped"
    skipped.mkdir()
    textfile_dir = _run(
        skipped, "longhorn-backup-health", uv_body=reader, env={"BOOT_GRACE": "1"}
    )
    assert list(textfile_dir.iterdir()) == []


def test_each_problem_class_the_reader_names_is_a_detail_series(tmp_path):
    reader = _reader("down", causes="tier-coverage etcd-s3")
    textfile_dir = _run(tmp_path, "longhorn-backup-health", uv_body=reader)
    series = _series(textfile_dir, "longhorn-backup-health")
    details = {k: v for k, v in series.items() if k.startswith("homelab_check_detail")}
    assert details == {
        'homelab_check_detail{check="longhorn-backup-health",detail="tier-coverage"}': "1",
        'homelab_check_detail{check="longhorn-backup-health",detail="etcd-s3"}': "1",
    }


def test_the_readers_metric_lines_reach_the_textfile(tmp_path):
    lines = [
        f'homelab_restore_failed_days_left{{check="longhorn-backup-health",volume="{pvc}"}} {days}'
        for pvc, days in (("notes-data", 7), ("airflow-postgres-data-19", -1))
    ]
    reader = _reader("down", causes="failed-restore", metrics="\n".join(lines))
    textfile_dir = _run(tmp_path, "longhorn-backup-health", uv_body=reader)
    series = _series(textfile_dir, "longhorn-backup-health")
    name = 'homelab_restore_failed_days_left{check="longhorn-backup-health",volume='
    assert {k: v for k, v in series.items() if k.startswith(name)} == {
        f'{name}"notes-data"}}': "7",
        f'{name}"airflow-postgres-data-19"}}': "-1",
    }


def test_a_crashed_reader_writes_red_with_no_detail_series(tmp_path):
    reader = _reader("down", causes="tier-coverage") + "exit 1\n"
    textfile_dir = _run(tmp_path, "longhorn-backup-health", uv_body=reader)
    series = _series(textfile_dir, "longhorn-backup-health")
    assert series['homelab_check_success{check="longhorn-backup-health"}'] == "0"
    assert not any(k.startswith("homelab_check_detail") for k in series)
