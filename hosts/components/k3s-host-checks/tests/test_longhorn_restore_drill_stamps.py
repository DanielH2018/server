#!/usr/bin/env python3
"""The restore drill's stamp ConfigMap, as checks 7, 8 and 13, the upgrade gate and the state page read it.

They all read through `from_configmap`. An absent ConfigMap, or one with no `last-success`, is a
drill that has never passed.

The tests after `_drill_cm` run the backup-health reader as a subprocess against the shared stub
kubectl, whose ConfigMap branch answers `STUB_DRILL_CM`.

Run: uv run pytest hosts/components/k3s-host-checks/tests/test_longhorn_restore_drill_stamps.py
"""

import json

import pytest

from lib.longhorn_lib import longhorn_restore_drill_stamps as stamps
from _longhorn_reader_stubs import (
    NOW,
    _backup_list_body,
    _rfc3339,
    causes,
    run_reader,
    verdict,
)

CREATED = "2027-01-01T00:00:00Z"
CREATED_EPOCH = 1_798_761_600.0


def _cm(data: dict[str, str]) -> dict:
    return {
        "kind": "ConfigMap",
        "metadata": {"name": stamps.CONFIGMAP, "creationTimestamp": CREATED},
        "data": data,
    }


def test_the_configmap_arm_reads_every_key_the_checks_use():
    doc = _cm(
        {
            "last-success": f"{int(NOW)}\n",
            "candidates": "pvc-a\npvc-b\n",
            "seen.pvc-a": f"{int(NOW - 3600)}",
            "seen.pvc-b": "not-an-epoch",
            "success.pvc-a": f"{int(NOW)}\n",
            "failing.pvc-b": f"{int(NOW - 7200)}",
            "excluded_oversize": "big\t5368709120\n",
            "excluded_nopvc": "orphan\n",
            "attempts.pvc-a": f"{int(NOW)}",
        }
    )
    got = stamps.from_configmap(doc, "homelab")
    assert got == stamps.DrillStamps(
        where="configmap homelab/longhorn-restore-drill-stamps key last-success",
        last_success=f"{int(NOW)}",
        candidates=["pvc-a", "pvc-b"],
        seen={"pvc-a": NOW - 3600},
        seen_default=CREATED_EPOCH,
        success={"pvc-a": f"{int(NOW)}"},
        failing={"pvc-b": NOW - 7200},
        excluded_oversize=[("big", 5368709120)],
        excluded_nopvc=["orphan"],
    )


def test_an_absent_or_stampless_configmap_is_a_drill_that_never_passed():
    """Neither is a pass: check 7 and the upgrade gate read `last_success` None as never run."""
    for doc in (None, _cm({}), _cm({"candidates": "pvc-z\n"})):
        got = stamps.from_configmap(doc, "homelab")
        assert got.last_success is None
        assert (
            got.where
            == "configmap homelab/longhorn-restore-drill-stamps key last-success"
        )


def test_an_empty_answer_is_an_absent_configmap_and_garbage_is_a_failed_read():
    assert stamps.parse_configmap("") is None
    assert stamps.parse_configmap('{"kind": "ConfigMap"}') == {"kind": "ConfigMap"}
    for body in ("null", '{"kind": "Secret"}', "not json"):
        with pytest.raises(ValueError, match="not a ConfigMap"):
            stamps.parse_configmap(body)


def _drill_cm(data: dict[str, str]) -> str:
    """`STUB_DRILL_CM`: the stamp ConfigMap as `kubectl get -o json` prints it."""
    return json.dumps(
        {
            "kind": "ConfigMap",
            "metadata": {"creationTimestamp": _rfc3339(NOW - 30 * 86400)},
            "data": data,
        }
    )


HOUR_AGO = str(int(NOW - 3600))


@pytest.mark.parametrize(
    ("data", "word", "says"),
    [
        pytest.param(
            {
                "last-success": HOUR_AGO,
                "candidates": "pvc-a\n",
                "seen.pvc-a": HOUR_AGO,
            },
            "up",
            "",
            id="every-candidate-seen",
        ),
        pytest.param(
            {"last-success": str(int(NOW - 4 * 86400))},
            "down",
            "last successful restore drill was 4d ago",
            id="stale-stamp",
        ),
        # The creation-time rule must not mask the empty-seen guard.
        pytest.param(
            {"last-success": HOUR_AGO, "candidates": "pvc-a\n"},
            "down",
            "restore-drill state did not persist",
            id="no-seen-entry",
        ),
        # The ConfigMap is 30 days old. A reader that dropped `seen_default` would skip pvc-b.
        pytest.param(
            {
                "last-success": HOUR_AGO,
                "candidates": "pvc-a\npvc-b\n",
                "seen.pvc-a": HOUR_AGO,
            },
            "down",
            "not restore-proven in 7d: pvc-b",
            id="unseen-candidate-past-the-creation-time",
        ),
    ],
)
def test_the_reader_judges_the_configmaps_stamp_and_candidates(
    tmp_path, data: dict[str, str], word: str, says: str
):
    out = run_reader(tmp_path, STUB_DRILL_CM=_drill_cm(data))

    assert verdict(out).startswith(f"{word}\t"), out
    assert says in out, out


@pytest.mark.parametrize(
    ("failed_fetch", "days"),
    [
        pytest.param("", "12", id="one-newer-copy-of-the-fourteen-the-job-keeps"),
        pytest.param("backups", "-1", id="still-named-when-the-backup-list-fails"),
    ],
)
def test_reader_names_a_volume_that_failed_its_test_and_the_retry(
    tmp_path, failed_fetch, days
):
    """A made-up failure: `web-data` failed twice since its last pass, `weekly-data` passed since."""
    recent = _rfc3339(NOW - 60)
    passed = NOW - 10 * 86400
    cm = _drill_cm(
        {
            "last-success": str(int(NOW - 3600)),
            "candidates": "web-data\nweekly-data\n",
            "seen.web-data": str(int(NOW - 86400)),
            "seen.weekly-data": str(int(NOW - 86400)),
            "success.web-data": str(int(passed + 60)),
            "success.weekly-data": str(int(NOW - 3600)),
            "failing.web-data": str(int(NOW - 7200)),
        }
    )
    out = run_reader(
        tmp_path,
        STUB_DRILL_CM=cm,
        STUB_BACKUPS=_backup_list_body(
            ("pvc-web-data", recent, "daily-backup"),
            ("pvc-weekly-data", recent, "weekly-backup-d4"),
            ("pvc-web-data", _rfc3339(passed), "daily-backup"),
        ),
        STUB_FAIL_BRANCH=failed_fetch,
    )

    assert "failed-restore" in causes(tmp_path)
    *_, series = (tmp_path / "metrics").read_text().splitlines()
    name = "homelab_restore_failed_days_left"
    assert series == (
        f'{name}{{check="longhorn-backup-health",volume="web-data"}} {days}'
    )
    assert verdict(out).startswith("down\t"), out
