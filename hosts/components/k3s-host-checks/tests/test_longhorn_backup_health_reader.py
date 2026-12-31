#!/usr/bin/env python3
"""The Longhorn backup-health reader run as a real subprocess, against stub `kubectl` scripts.

`test_longhorn_backup_health.py` keeps the pure decision arms. What only a subprocess run can
pin: env parsing, the argv shape host_lib.kubectl_runner builds, the up/down<TAB>msg contract the
shim's branches depend on, and the reader's own `log<TAB>` lines.

Run: uv run pytest hosts/components/k3s-host-checks/tests/test_longhorn_backup_health_reader.py
"""

import json
import re
import subprocess
from pathlib import Path

import pytest

from _longhorn_reader_stubs import (
    NOW,
    _backup_list_body,
    _grace_pair_stub_kubectl,
    _reader_env,
    _rfc3339,
    etcd_snapshots_body,
    fresh_drill_cm,
    logged,
    reader_argv,
    run_reader,
    verdict,
)
from lib.repo_paths import K3S_FILES, REPO


def _run_entry(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the reader file as the shim does, through its own entry line."""
    return subprocess.run(
        reader_argv(), capture_output=True, text=True, env=env, timeout=30
    )


def test_reader_exits_nonzero_naming_a_missing_env_var(tmp_path):
    """A shim that stops exporting a var must be LOUD, not silently fall back to a stale constant.

    Every LONGHORN_* var is required. This drops one from the
    otherwise-complete env and asserts the reader exits nonzero and names it — which is exactly
    what the shim's `if ! OUT=$(...)` / `[[ $RC -ne 0 ]]` branch turns into a `reader failed`
    push, rather than a wrong-but-plausible verdict computed from a hardcoded fallback.
    """
    env = _reader_env(tmp_path, LONGHORN_BACKUP_KUBECTL="/bin/false")
    del env["LONGHORN_BACKUP_MAX_AGE_HOURS"]

    proc = _run_entry(env)
    assert proc.returncode != 0
    assert "LONGHORN_BACKUP_MAX_AGE_HOURS" in proc.stderr


def test_reader_green_path_pins_the_transport(tmp_path):
    """Every query answered, verdict UP: the argv and the record readers meet real shapes."""
    out = run_reader(tmp_path)
    assert verdict(out).startswith("up\t"), out
    assert "backup target(s) default r2 armed" in out
    assert "2 backed-up volume(s) covered across daily+weekly" in out
    assert "newest S3 etcd snapshot 1h old" in out


def test_reader_derives_the_snapshot_bound_from_the_installed_drop_in(tmp_path):
    """A snapshot 20h old is stale on the 12-hour schedule and fresh on a 24-hour one."""
    snapshots = etcd_snapshots_body(("s3://b/offbox", NOW - 20 * 3600, True))
    stale = run_reader(tmp_path, STUB_ETCD_SNAPSHOTS=snapshots)
    assert verdict(stale).startswith("down\t"), stale
    assert "newest S3 etcd snapshot is 20h old (limit 14h" in stale

    drop_in = tmp_path / "daily.yaml"
    drop_in.write_text('etcd-s3: true\netcd-snapshot-schedule-cron: "0 0 * * *"\n')
    fresh = run_reader(
        tmp_path, STUB_ETCD_SNAPSHOTS=snapshots, LONGHORN_ETCD_DROP_IN=str(drop_in)
    )
    assert verdict(fresh).startswith("up\t"), fresh


def test_reader_is_down_on_an_empty_volume_list(tmp_path):
    """An empty list would otherwise check nothing and read green."""
    out = run_reader(tmp_path, STUB_VOLUMES='{"items": []}')

    assert verdict(out).startswith("down\t"), out
    assert "no volume is in a backup tier" in out, out
    assert "detail\ttier-coverage" in out.splitlines(), out


def test_a_dead_api_server_is_one_problem_class(tmp_path):
    out = run_reader(tmp_path, Path("/bin/false"))

    assert verdict(out).startswith("down\t"), out
    details = [line for line in out.splitlines() if line.startswith("detail\t")]
    assert details == ["detail\tbackup-list"], out


def test_reader_argv_hands_now_to_main(tmp_path):
    """The green fixture judged from 40 days later is stale.

    NOW sits ahead of the real clock, so a harness that ran the reader against `time.time()`
    would read every fixture as fresh and the green path would pass for the wrong reason.
    """
    out = run_reader(tmp_path, now=NOW + 40 * 86400)
    assert verdict(out).startswith("down\t"), out
    assert "default/web-data (daily, 960h)" in out, out


@pytest.mark.parametrize(
    ("branch", "named"),
    [
        ("targets", "backup target list fetch failed (rc=124)"),
        ("jobs", "recurring job list fetch failed (rc=124)"),
        ("backups", "backup list fetch failed (rc=124)"),
        ("volumes", "volume list fetch failed (rc=124)"),
        ("drill-stamps", "restore-drill stamp ConfigMap fetch failed (rc=124)"),
        ("etcd-snapshots", "etcd snapshot list fetch failed (rc=124)"),
    ],
)
def test_a_timed_out_fetch_is_flagged_by_name(tmp_path, branch, named):
    """rc 124 is host_lib's timeout code — the case that must not read as an empty result.

    None of these fetches may turn a nonzero rc into `[]`: a check that reads empty as clean
    ("nothing errored", or a volume silently dropped from the coverage count) would leave the
    whole verdict UP with a quietly smaller number in it after a 30s API-server timeout on one
    call. Every one of them is the same problem class.
    """
    out = run_reader(tmp_path, STUB_FAIL_BRANCH=branch)

    assert verdict(out).startswith("down\t"), out
    log = logged(out)
    assert named in log, log
    assert f"STUB_FETCH_FAILED {branch}" in log, log
    assert "detail\tbackup-list" in out.splitlines(), out


@pytest.mark.parametrize(
    ("branch", "named"),
    [
        ("targets", "backup target list fetch returned an unparseable body"),
        ("jobs", "recurring job list fetch returned an unparseable body"),
        ("backups", "backup list fetch returned an unparseable body"),
        ("volumes", "volume list fetch returned an unparseable body"),
        (
            "drill-stamps",
            "restore-drill stamp ConfigMap fetch returned an unparseable body",
        ),
        ("etcd-snapshots", "etcd snapshot list fetch returned an unparseable body"),
    ],
)
def test_an_unparseable_json_body_is_flagged_by_name(tmp_path, branch, named):
    """A `null` body parses cleanly and carries no `items` — kubectl's answer on a truncated read.

    `json.loads("null")` returns None rather than raising, so an `except ValueError` alone would
    reach `.get("items")` as an AttributeError instead of a verdict.
    """
    out = run_reader(tmp_path, STUB_NULL_BRANCH=branch)

    assert verdict(out).startswith("down\t"), out
    log = logged(out)
    assert named in log, log


@pytest.mark.parametrize("key", ["excluded_oversize", "excluded_nopvc"])
def test_reader_is_up_with_an_empty_exclusion_key(tmp_path, key):
    """The drill writes an empty key when it excludes nothing."""
    out = run_reader(tmp_path, STUB_DRILL_CM=fresh_drill_cm(**{key: ""}))

    assert verdict(out).startswith("up\t"), out


def test_reader_does_not_count_an_errored_backup_as_a_copy(tmp_path):
    recent = _rfc3339(NOW - 60)
    listing = json.loads(
        _backup_list_body(
            ("pvc-web-data", recent, "daily-backup"),
            ("pvc-weekly-data", recent, "weekly-backup-d4"),
        )
    )
    listing["items"][1]["status"]["state"] = "Error"

    out = run_reader(tmp_path, STUB_BACKUPS=json.dumps(listing))

    assert "no offsite copy at all: default/weekly-data" in out, out


def test_reader_names_each_problem_class_once_ahead_of_its_verdict(tmp_path):
    """Two drill exclusions are one `restore-drill` class; a missing drop-in adds `etcd-s3`.

    The snapshot list would fail, and a reader with no drop-in must not ask for it.
    """
    out = run_reader(
        tmp_path,
        STUB_DRILL_CM=fresh_drill_cm(
            excluded_oversize=f"jellyfin-config\t{5 * 2**30}\n",
            excluded_nopvc="pvc-released\n",
        ),
        STUB_FAIL_BRANCH="etcd-snapshots",
        LONGHORN_ETCD_DROP_IN=str(tmp_path / "absent" / "50-homelab.yaml"),
    )

    *ahead, last = out.splitlines()
    details = [line for line in ahead if not line.startswith("log\t")]
    assert details == ["detail\trestore-drill", "detail\tetcd-s3"], out
    assert last.startswith("down\t"), out
    assert "jellyfin-config (5.00 GiB)" in out, out
    assert "no bound PVC" in out and "pvc-released" in out, out
    assert "etcd snapshot drop-in missing" in out, out
    assert "etcd snapshot list" not in out, out


def test_the_runbook_explains_each_problem_class():
    """The alert prints the class, and its runbook table is where a reader looks it up."""
    runbook = (REPO / "docs/monitoring/alerting/alert-runbooks.md").read_text()
    section = runbook.split("### `LonghornBackupHealthFailed`\n")[1].split("\n### ")[0]
    first_cells = re.findall(r"^\| (`.*?) \|", section, re.M)
    explained = re.findall(r"`([\w-]+)`", " ".join(first_cells))
    reader = (K3S_FILES / "longhorn_backup_health.py").read_text()
    printed = re.findall(r'(?:classes\.close|self\._name)\("(.+?)"\)', reader)
    assert sorted(explained) == sorted(printed)


def test_a_volume_moved_into_the_tier_is_graced_from_its_tier_since_stamp(tmp_path):
    """A volume created days ago and moved into the daily tier moments ago is graced.

    Its target is blank, so the stamp must keep its own column rather than read as the target.
    """
    stub = _grace_pair_stub_kubectl(
        tmp_path,
        created_ts=_rfc3339(NOW - 3 * 86400),
        old_backup_ts=_rfc3339(NOW - 3600),
        new_target="",
        tier_since=_rfc3339(NOW - 30),
    )
    out = run_reader(tmp_path, stub, STUB_R2_URL="", STUB_DAILY_CRON="30 3 * * *")
    assert verdict(out).startswith("up\t"), out
    assert "awaiting their first scheduled backup" in out, out
    assert "default/new-data" in out, out
