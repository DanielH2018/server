"""Which volume and which backup the nightly restore drill restores, and when it runs.

Run: uv run pytest tests/longhorn/test_longhorn_restore_drill.py
"""

import itertools
import json
from pathlib import Path

from _helpers import load_yaml
from _k8s_render import rendered_role_docs
from _restore_drill import DRILL_DEFAULTS, backup, harness, selected
from lib import yaml_fast
from lib.estate import group_var, host_names, host_vars
from lib.json_types import as_object


def test_drill_restores_the_newest_completed_backup_into_a_like_volume(
    tmp_path: Path,
) -> None:
    """The size, block size and target come off the live Volume, never off a default.

    Longhorn refuses a size that is not a multiple of the block size, and the global block size
    differs from that of the volumes created before it was raised.
    """
    run = harness(tmp_path, ["a-config"])
    volumes = json.loads((run.fixtures / "volumes.json").read_text())
    volumes["items"][0]["spec"] = {
        "size": "104857600",
        "backupBlockSize": "2097152",
        "backupTargetName": "r2",
    }
    (run.fixtures / "volumes.json").write_text(json.dumps(volumes))
    backups = [
        backup("a-config", "newest-completed", taken="2026-09-20"),
        backup("a-config", "unfinished", "InProgress", "2026-09-21"),
        backup("b-config", "of-another-volume", taken="2026-09-22"),
        backup("a-config", "older", taken="2026-09-13"),
    ]
    (run.fixtures / "backups.json").write_text(json.dumps({"items": backups}))
    run()
    applied: dict = as_object(
        next(yaml_fast.safe_load_all((run.fixtures / "applied.yaml").read_text())),
        "applied.yaml",
    )
    spec = applied["spec"]
    assert spec["fromBackup"].endswith("?backup=newest-completed&volume=pvc-a-config")
    assert spec["size"] == "104857600"
    assert spec["backupBlockSize"] == "2097152"
    assert spec["backupTargetName"] == "r2"


def test_rotation_selects_by_attempt_not_by_success(tmp_path: Path) -> None:
    """Selecting on last SUCCESS picks one broken volume every night and starves the others.

    Here `a-config` has never succeeded but was attempted last, with its retry spent. `b-config`
    succeeded long ago and was attempted long ago. The rotation must pick `b-config`.
    """
    run = harness(tmp_path, ["a-config", "b-config"])
    run.seed(
        {
            "attempts.a-config": 1_750_000_000,
            "retries.a-config": 1_750_000_001,
            "attempts.b-config": 1_700_000_000,
            "success.b-config": 1_700_000_000,
        }
    )
    assert selected(run, run()) == "b-config"


def test_drill_reports_a_failed_probe_pod_distinctly(tmp_path: Path) -> None:
    """A pod that crashed says nothing about the volume — do not blame the data for it."""
    run = harness(tmp_path, ["a-config"])
    proc = run(restore="pass", env={"K3S_STUB_PHASE": "Failed"})
    assert proc.returncode == 1, proc.stderr
    assert "probe pod Failed" in proc.stderr, proc.stderr
    assert "no files" not in proc.stderr, proc.stderr
    assert "success.a-config" not in run.cm


def _starts(cron: str) -> list[int]:
    """The seconds past midnight at which `cron` starts on a day it runs."""
    minute, hours = cron.split()[:2]
    return [int(hour) * 3600 + int(minute) * 60 for hour in hours.split(",")]


def test_both_drill_slots_follow_the_days_backup_jobs_and_clear_each_other() -> None:
    """A drill that ran first could spend the B2 download cap the weekly backup needs.

    The cap resets at 00:00 UTC, so a slot later the same day is the only one that cannot. Both
    slots also follow the trim and every host's Sunday reboot.
    """
    (cronjob,) = [
        d
        for *_, d in rendered_role_docs("longhorn-restore-drill")
        if d["kind"] == "CronJob"
    ]
    schedule = cronjob["spec"]["schedule"]
    assert schedule.split()[2:] == ["*", "*", "*"], (
        "the drill must run every night for the rotation to cover the fleet"
    )
    slots = _starts(schedule)
    jobs = {
        d["metadata"]["name"]: _starts(d["spec"]["cron"])
        for *_, d in rendered_role_docs("longhorn-backup")
        if d["kind"] == "RecurringJob"
    }
    assert {"daily-backup", "weekly-backup-d0", "weekly-backup-d6", "trim"} <= set(jobs)
    early = {name for name, starts in jobs.items() if max(starts) + 3600 > min(slots)}
    assert not early, f"a drill starts within an hour of these jobs: {sorted(early)}"
    reboot_hours = [int(group_var("weekly_reboot_hour"))] + [
        vars_["weekly_reboot_hour"]
        for host in host_names()
        if "weekly_reboot_hour" in (vars_ := host_vars(host))
    ]
    assert min(slots) >= (max(reboot_hours) + 1) * 3600

    defaults: dict = as_object(load_yaml(DRILL_DEFAULTS), "defaults/main.yml")
    killed_run_s = (
        defaults["longhorn_restore_drill_deadline_seconds"]
        + defaults["longhorn_restore_drill_grace_seconds"]
    )
    gaps = [later - earlier for earlier, later in itertools.pairwise(slots)]
    assert min(gaps) > killed_run_s, (
        "a run would start before the sweep may remove a killed run's leftovers"
    )
