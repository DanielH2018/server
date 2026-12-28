#!/usr/bin/env python3
"""The Longhorn backup-health reader run as a real subprocess, against stub `kubectl` scripts.

`test_longhorn_backup_health.py` keeps the pure decision arms. What only a subprocess run can
pin: env parsing, the argv shape host_lib.kubectl_runner builds, the up/down<TAB>msg contract the
shim's branches depend on, and the reader's own `log<TAB>` lines.

Run: uv run pytest hosts/components/k3s-host-checks/tests/test_longhorn_backup_health_reader.py
"""

import json
import subprocess

import pytest

from lib.proc_testing import write_exec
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


def _run_entry(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the reader file as the shim does, through its own entry line."""
    return subprocess.run(
        reader_argv(), capture_output=True, text=True, env=env, timeout=30
    )


def test_reader_pins_the_journal_transport(tmp_path):
    """Check 9's B2 arm shells out to journalctl correctly, which no pure-function test can see.

    The stub asserts the argv the reader builds — the `-t <tag>` selector, the `--since -Nh`
    window from LONGHORN_CRON_EVIDENCE_WINDOW_HOURS, and `--output=cat`, which is what makes each
    stdout line one journal message. Get any of those wrong against the real journalctl and the
    read still exits 0 with output the parse silently finds nothing in, so this is the seam.
    """
    stub = write_exec(
        tmp_path / "stub-journalctl",
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$*" | grep -q -- "--since -26h" || exit 64\n'
        'printf "%s\\n" "$*" | grep -q -- "--output=cat" || exit 64\n'
        'case "$*" in\n'
        '  *"-t b2-retention"*) echo "b2-retention: FAILED 1: a/pvc-a/x.blk" ;;\n'
        "  *) exit 64 ;;\n"
        "esac\n",
    )

    env = _reader_env(
        tmp_path,
        LONGHORN_BACKUP_KUBECTL="/bin/false",
        LONGHORN_JOURNALCTL=str(stub),
    )

    proc = _run_entry(env)
    assert proc.returncode == 0, proc.stderr
    # Rank-1 kubectl failures win the push slot, so the B2 verdict is read from the reader's full
    # logged message.
    assert "b2-retention reported FAILED" in logged(proc.stdout)


def test_reader_exits_nonzero_naming_a_missing_env_var(tmp_path):
    """A shim that stops exporting a var must be LOUD, not silently fall back to a stale constant.

    Every LONGHORN_* var is required. This drops one from the
    otherwise-complete env and asserts the reader exits nonzero and names it — which is exactly
    what the shim's `if ! OUT=$(...)` / `[[ $RC -ne 0 ]]` branch turns into a `reader failed`
    push, rather than a wrong-but-plausible verdict computed from a hardcoded fallback.
    """
    env = _reader_env(tmp_path, LONGHORN_BACKUP_KUBECTL="/bin/false")
    del env["LONGHORN_DAILY_BACKUP_BUDGET"]

    proc = _run_entry(env)
    assert proc.returncode != 0
    assert "LONGHORN_DAILY_BACKUP_BUDGET" in proc.stderr


def test_reader_exits_nonzero_on_an_unrecognized_bool_env(tmp_path):
    """An expected-cron flag must REFUSE an unrecognized value, not fold it into False.

    `_require_bool_env` backs LONGHORN_B2_RETENTION_CRON_EXPECTED, and False there means a
    missing cron goes unreported. A typo'd or truncated export must fail loudly the way a
    missing var does, not fold silently into "not expected".
    """
    env = _reader_env(
        tmp_path,
        LONGHORN_BACKUP_KUBECTL="/bin/false",
        LONGHORN_B2_RETENTION_CRON_EXPECTED="maybe",
    )
    proc = _run_entry(env)
    assert proc.returncode != 0
    assert "LONGHORN_B2_RETENTION_CRON_EXPECTED" in proc.stderr
    assert "maybe" in proc.stderr


def test_reader_green_path_pins_the_transport(tmp_path):
    """Every query answered, verdict UP: the jsonpath literals and row readers meet real shapes."""
    out = run_reader(tmp_path)
    assert verdict(out).startswith("up\t"), out
    assert "backup target(s) default r2 available" in out
    assert "2 backed-up volume(s) covered across daily+weekly" in out
    assert "2 B2 backup(s)/24h (budget 16)" in out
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


def test_reader_pages_when_the_trim_cronjob_is_gone(tmp_path):
    """Check 10 through the real wiring: the CronJob read reaches the verdict.

    The green path above proves the logic stays quiet; this proves the reader actually reads
    the trim CronJob, rather than the arm being unreachable in production.
    """
    out = run_reader(tmp_path, STUB_TRIM_CRONJOB="")

    assert verdict(out).startswith("down\t"), out
    assert "the trim RecurringJob has no CronJob" in out, out


def test_reader_pages_naming_a_volume_the_trim_failed_on(tmp_path):
    """Check 9 through the real pod-log read, which the trim arm shares with check 11."""
    failed = (
        f'[pod/trim-1-abcde/trim] time="{_rfc3339(NOW - 30)}" level=error '
        'msg="Failed to run volume job" job=trim volume=pvc-web-data\n'
    )
    out = run_reader(tmp_path, STUB_POD_LOGS=failed)

    assert verdict(out).startswith("down\t"), out
    assert "the trim job failed on 1 volume(s)" in out, out
    assert "pvc-web-data" in out, out


def test_reader_argv_hands_now_to_main(tmp_path):
    """The green fixture judged from 40 days later is stale.

    NOW sits ahead of the real clock, so a harness that ran the reader against `time.time()`
    would read every fixture as fresh and the green path would pass for the wrong reason.
    """
    out = run_reader(tmp_path, now=NOW + 40 * 86400)
    assert verdict(out).startswith("down\t"), out
    assert "960h old (limit 30h)" in out, out


@pytest.mark.parametrize(
    ("branch", "named"),
    [
        ("targets", "backup target list fetch failed (rc=124)"),
        ("jobs", "recurring job list fetch failed (rc=124)"),
        ("backups", "backup list fetch failed (rc=124)"),
        ("tier-default", "daily tier volumes fetch failed (rc=124)"),
        ("r2", "r2 volume set fetch failed (rc=124)"),
        ("failed-jobs", "failed-jobs fetch failed (rc=124)"),
        ("pod-logs", "recurring-job pod logs fetch failed (rc=124)"),
        ("drill-stamps", "restore-drill stamp ConfigMap fetch failed (rc=124)"),
        ("trim-cronjob", "could not read the trim CronJob"),
        ("etcd-snapshots", "etcd snapshot list fetch failed (rc=124)"),
    ],
)
def test_a_timed_out_fetch_is_flagged_by_name(tmp_path, branch, named):
    """rc 124 is host_lib's timeout code — the case that must not read as an empty result.

    None of these fetches may turn a nonzero rc into `[]`/`set()`: a check that reads
    empty as clean ("nothing errored", "no failed jobs", or a tier silently dropped from the
    coverage count) would leave the whole verdict UP with a quietly smaller number in it after
    a 30s API-server timeout on one call.
    """
    out = run_reader(tmp_path, STUB_FAIL_BRANCH=branch)

    assert verdict(out).startswith("down\t"), out
    log = logged(out)
    assert named in log, log
    # The trim line is the one that carries no kubectl error text.
    assert branch == "trim-cronjob" or f"STUB_FETCH_FAILED {branch}" in log, log


@pytest.mark.parametrize(
    ("branch", "named"),
    [
        ("targets", "backup target list fetch returned an unparseable body"),
        ("jobs", "recurring job list fetch returned an unparseable body"),
        ("backups", "backup list fetch returned an unparseable body"),
        ("failed-jobs", "failed-jobs fetch returned an unparseable body"),
        (
            "drill-stamps",
            "restore-drill stamp ConfigMap fetch returned an unparseable body",
        ),
        ("trim-cronjob", "could not read the trim CronJob"),
        ("etcd-snapshots", "etcd snapshot list fetch returned an unparseable body"),
    ],
)
def test_an_unparseable_json_body_is_flagged_by_name(tmp_path, branch, named):
    """A `null` body parses cleanly and carries no `items` — kubectl's answer on a truncated read.

    `json.loads("null")` returns None rather than raising, so the reader's old `except ValueError`
    never saw this one: it reached `.get("items")` as an AttributeError. Only the two `-o json`
    fetches are covered — for the jsonpath fetches a garbage body is indistinguishable from
    data, and a malformed jsonpath makes kubectl exit nonzero, which the rc pair above covers.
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


@pytest.mark.parametrize(("failed_ago_s", "status"), [(7200, "up"), (30, "down")])
def test_reader_clears_a_failed_job_only_on_a_later_backup_of_its_volumes(
    tmp_path, failed_ago_s, status
):
    """The green path's backups are 60s old, and `daily-backup` holds `pvc-web-data`."""
    job = {
        "metadata": {
            "name": "daily-backup-1",
            "labels": {"recurring-job.longhorn.io": "daily-backup"},
        },
        "status": {
            "conditions": [
                {
                    "type": "Failed",
                    "status": "True",
                    "lastTransitionTime": _rfc3339(NOW - failed_ago_s),
                }
            ]
        },
    }

    out = run_reader(tmp_path, STUB_FAILED_JOBS=json.dumps({"items": [job]}))

    assert verdict(out).startswith(f"{status}\t"), out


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


def test_reader_pages_naming_a_weekly_volume_its_job_skipped(tmp_path):
    """Check 11 through the real log read: a skip after the volume's last backup goes DOWN.

    The green path is the clean half: the same fixture with no skip line in the pod logs is UP.
    """
    skip = (
        "[pod/weekly-backup-d4-1-abcde/weekly-backup-d4] "
        f'time="{_rfc3339(NOW - 30)}" level=warning '
        'msg="Cannot create job for pvc-weekly-data volume in state attached"\n'
    )

    out = run_reader(tmp_path, STUB_POD_LOGS=skip)

    assert verdict(out).startswith("down\t"), out
    assert "default/weekly-data (weekly-backup-d4" in out, out


def test_reader_ignores_a_daily_volume_its_job_skipped(tmp_path):
    """The reader builds check 11's scope from the weekly shards only, so a daily skip stays UP.

    The next night's run closes a daily skip; see `DECIDED: only weekly-tier volumes are
    checked` in longhorn_skipped_volumes_logic.py.
    """
    skip = (
        "[pod/daily-backup-1-abcde/daily-backup] "
        f'time="{_rfc3339(NOW - 30)}" level=warning '
        'msg="Cannot create job for pvc-web-data volume in state attached"\n'
    )

    out = run_reader(tmp_path, STUB_POD_LOGS=skip)

    assert verdict(out).startswith("up\t"), out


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
