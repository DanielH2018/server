"""`runbook_gates.py etcd-restore` against stamps in `tmp_path` and a fake kubectl: each gate's
clean/flagged pair, the stop order, and the exit code naming the gate.

Run: uv run pytest scripts/deploy_tools/tests/runbook_gates/test_runbook_gates_etcd_restore.py
"""

import io

import pytest
from _gates_fakes import fake_tools
from deploy_tools.runbook_gates_lib import etcd_restore as gates

from lib.repo_paths import REPO as _REPO
from lib.proc_testing import fake_bin, run

_RUNBOOK = _REPO / "docs" / "recovery/k3s-etcd-restore.md"

NOW = 1_800_000_000.0
DAY = 86400.0

SNAPSHOT = "offbox-daniel-box-1789958702.zip"


def _stamp(epoch: float) -> str:
    # The drill script's own format, four `key=value` lines.
    return (
        f"mode=list-only\nsnapshot=offbox-daniel-box-1789958702.zip\n"
        f"utc=2026-09-21T10:20:03Z\nepoch={int(epoch)}\n"
    )


@pytest.fixture
def drill_dir(tmp_path):
    d = tmp_path / "etcd-restore-drill"
    d.mkdir()
    (d / gates.DRILL_STAMP).write_text(_stamp(NOW - DAY))
    return d


@pytest.fixture
def homelab_dir(tmp_path):
    d = tmp_path / "homelab"
    d.mkdir()
    (d / gates.TOKEN_STAMP).write_text("0" * 64 + "\n")
    return d


def _snapshot_file(name: str, ready=True, location: str = "", error: str = "") -> dict:
    status: dict = {"readyToUse": ready}
    if error:
        status["error"] = {"message": error}
    return {
        # k3s names the CR after the node and a hash, not the snapshot; the restore flag takes
        # `spec.snapshotName`, so the gate matches on it.
        "metadata": {"name": f"s3-{name}-9f2c1a"},
        "spec": {
            "snapshotName": name,
            "location": location or f"s3://bucket/etcd-snapshots/{name}",
        },
        "status": status,
    }


def _not_restorable(doc: dict) -> list[str]:
    files = [gates.EtcdSnapshotFile.from_item(item) for item in doc.get("items", [])]
    return gates.snapshot_not_restorable(SNAPSHOT, files)


def _tools(*snapshot_files):
    return fake_tools({gates.SNAPSHOT_FILES_ARGS: {"items": list(snapshot_files)}})


@pytest.fixture
def tools():
    return _tools(_snapshot_file(SNAPSHOT))


def _run(drill_dir, homelab_dir, tools, now=NOW, only=None):
    out = io.StringIO()
    code = gates.run_gates(
        SNAPSHOT,
        str(drill_dir),
        str(homelab_dir),
        now=now,
        tools=tools,
        out=out,
        only=only,
    )
    return code, out.getvalue()


# Gate 1: the listing leg


def test_an_absent_stamp_or_directory_is_flagged(drill_dir, tmp_path):
    (drill_dir / gates.DRILL_STAMP).unlink()
    assert "has never passed here" in gates.unproven_listing(drill_dir, now=NOW)[0]
    found = gates.unproven_listing(tmp_path / "nowhere", now=NOW)
    assert len(found) == 1 and "not a directory" in found[0]


# Gate 2: the token baseline


def test_the_stamp_is_checked_for_existence_not_read(homelab_dir):
    # The real stamp is root-only 0600; an unreadable one must still pass.
    (homelab_dir / gates.TOKEN_STAMP).chmod(0o000)
    try:
        assert gates.missing_token_baseline(homelab_dir) == []
    finally:
        (homelab_dir / gates.TOKEN_STAMP).chmod(0o600)


# Gate 3: the named snapshot


def test_an_unknown_name_is_flagged_and_lists_what_the_cluster_records():
    doc = {"items": [_snapshot_file("etcd-daniel-box-1789958700.zip")]}
    found = _not_restorable(doc)
    assert len(found) == 1
    assert f"no ETCDSnapshotFile records {SNAPSHOT}" in found[0]
    assert "records etcd-daniel-box-1789958700.zip" in found[0]
    assert "no snapshots at all" in _not_restorable({})[0]
    assert "ListObjectsV2" in found[0]


def test_a_snapshot_that_is_not_ready_to_use_is_flagged_with_its_error():
    doc = {
        "items": [
            _snapshot_file(SNAPSHOT, ready=False, error="failed to upload snapshot")
        ]
    }
    found = _not_restorable(doc)
    assert len(found) == 1
    assert "readyToUse=False" in found[0] and "failed to upload snapshot" in found[0]
    # A CR with no `readyToUse` at all is not a pass either: absent is not true.
    doc = {"items": [{"spec": {"snapshotName": SNAPSHOT}}]}
    assert "readyToUse=None" in _not_restorable(doc)[0]


def test_one_usable_copy_clears_the_restore_and_each_copy_is_named(
    drill_dir, homelab_dir, capsys
):
    local = _snapshot_file(SNAPSHOT, location=f"file:///var/lib/db/{SNAPSHOT}")
    bucket = _snapshot_file(SNAPSHOT, ready=False, error="failed to upload snapshot")
    code, _ = _run(drill_dir, homelab_dir, _tools(local, bucket), only=3)
    assert code == 0
    usable, unusable = capsys.readouterr().out.splitlines()
    assert "readyToUse=True (location file://" in usable
    assert "readyToUse=False (location s3://" in unusable


# The runner: order, stop, exit code


def test_all_gates_passing_exits_zero(drill_dir, homelab_dir, tools):
    code, out = _run(drill_dir, homelab_dir, tools)
    assert code == 0, out
    assert out.count(" ok — ") == 3


def test_a_stale_listing_stops_at_gate_one(drill_dir, homelab_dir, tools):
    # The stamp is a day old at NOW, so it is 9 days old here and the window is 8.
    code, out = _run(drill_dir, homelab_dir, tools, now=NOW + 8 * DAY)
    assert code == 1
    assert "gate 2" not in out


def test_a_missing_baseline_is_gate_two(drill_dir, homelab_dir, tools):
    (homelab_dir / gates.TOKEN_STAMP).unlink()
    code, out = _run(drill_dir, homelab_dir, tools)
    assert code == 2
    assert "gate 1 ok" in out and "gate 3" not in out


def test_only_gate_three_runs_gate_three_and_nothing_else(
    drill_dir, homelab_dir, tools
):
    """The weekly drill's call. Gates 1 and 2 must not run: gate 1 reads the stamp that same
    drill writes, which is circular, and gate 2's stamp is the operator's to take."""
    # A stale gate-1 stamp and no gate-2 baseline at all — neither may affect the verdict.
    (drill_dir / gates.DRILL_STAMP).write_text(_stamp(NOW - 90 * DAY))
    (homelab_dir / gates.TOKEN_STAMP).unlink()
    code, out = _run(drill_dir, homelab_dir, tools, only=3)
    assert code == 0, out
    assert "gate 3 ok" in out
    assert "gate 1" not in out and "gate 2" not in out


def test_only_gate_three_still_exits_three_on_a_refusal(drill_dir, homelab_dir):
    """The exit code is the gate NUMBER, not a position in the sequence handed to the runner."""
    tools = _tools(_snapshot_file(SNAPSHOT, ready=False))
    code, out = _run(drill_dir, homelab_dir, tools, only=3)
    assert code == 3
    assert "readyToUse=False" in out


def test_the_gate_flag_reaches_run_gates_and_a_bad_one_is_usage():
    """`--gate 4` is the seam, so the flag's VALUE is proven to arrive without patching the
    module (the repo's monkeypatch ratchet) and without asking the cluster.

    Exit 64 is only reachable through `run_gates`' empty-selection branch: a `main` that parsed
    the flag and dropped its value would run all three gates and return 1, 2 or 69 instead.
    """
    assert gates.main(["--gate", "4", SNAPSHOT]) == gates.gate_runner.EX_USAGE
    # `--gate` with nothing usable after it, and the flag with no positional left, are usage.
    assert gates.main(["--gate"]) == gates.gate_runner.EX_USAGE
    assert gates.main(["--gate", "three", SNAPSHOT]) == gates.gate_runner.EX_USAGE
    assert gates.main(["--gate", "3"]) == gates.gate_runner.EX_USAGE


def test_the_runbook_listing_for_a_stopped_k3s_prints_bare_names(tmp_path):
    # The block runs for real against a stub curl, on a PATH holding no k3s binary.
    section = _RUNBOOK.read_text().partition("### Listing while k3s is stopped")[2]
    block = section.partition("```bash\n")[2].partition("```")[0]
    env_file = tmp_path / "etcd-s3.env"
    env_file.write_text(
        "AWS_ACCESS_KEY_ID=key-id\nAWS_SECRET_ACCESS_KEY=secret-key\n"
        "ETCD_S3_BUCKET=bucket\nETCD_S3_ENDPOINT=r2.example\n"
    )
    script = block.replace("sudo -i\n", "").replace(
        "/etc/rancher/k3s/etcd-s3.env", str(env_file)
    )
    stub_bin = fake_bin(
        tmp_path / "bin",
        curl=(
            f'echo "$@" > {tmp_path}/argv\n'
            f"cat > {tmp_path}/stdin\n"
            f"cat {tmp_path}/listing.xml\n"
        ),
    )
    newer = "offbox-daniel-box-1789958702.zip"
    older = "offbox-daniel-box-1789915502.zip"
    (tmp_path / "listing.xml").write_text(
        f"<ListBucketResult><Contents><Key>etcd-snapshots/{newer}</Key></Contents>"
        f"<Contents><Key>etcd-snapshots/{older}</Key></Contents></ListBucketResult>"
    )

    proc = run(
        ["bash", "-c", "set -o pipefail\n" + script],
        env={"PATH": "/usr/bin:/bin"},
        stub_bin=stub_bin,
    )

    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == [older, newer]
    argv = (tmp_path / "argv").read_text()
    assert "https://r2.example/bucket/?list-type=2" in argv
    assert "secret-key" not in argv
    assert "key-id:secret-key" in (tmp_path / "stdin").read_text()
