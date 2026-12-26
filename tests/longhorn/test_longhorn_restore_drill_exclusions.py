"""The restore drill publishes the backed-up volumes it never drills.

A volume over the actualSize cap, or one with no bound PVC, leaves the rotation and check 8's
coverage together, because check 8 iterates only the candidates. The drill writes
`excluded_oversize` and `excluded_nopvc` beside them, and the backup-health reader names every
volume in both.

Run: uv run pytest tests/longhorn/test_longhorn_restore_drill_exclusions.py
"""

from pathlib import Path

from _helpers import load_yaml
from lib.json_types import as_object

from _restore_drill import DRILL_DEFAULTS, harness

drill_defaults: dict = as_object(load_yaml(DRILL_DEFAULTS), "defaults/main.yml")
CAP = drill_defaults["k3s_longhorn_restore_drill_max_actual_bytes"]
KEPT = "a-config"
SKIPPED = "b-config"


def test_backed_volume_with_no_pvc_is_published_as_excluded(tmp_path: Path) -> None:
    run = harness(tmp_path, [KEPT, SKIPPED], no_pvc={SKIPPED})
    run()
    assert run.cm["excluded_nopvc"].splitlines() == [f"pvc-{SKIPPED}"]
    assert run.cm["candidates"].split() == [KEPT]


def test_backed_volume_over_the_cap_is_published_as_excluded(tmp_path: Path) -> None:
    run = harness(tmp_path, [KEPT, SKIPPED], actual_sizes={SKIPPED: CAP + 1})
    run()
    assert run.cm["excluded_oversize"].splitlines() == [f"{SKIPPED}\t{CAP + 1}"]
    assert run.cm["candidates"].split() == [KEPT]


def test_excluded_set_is_published_when_the_cap_leaves_nothing_eligible(
    tmp_path: Path,
) -> None:
    run = harness(tmp_path, [SKIPPED], actual_sizes={SKIPPED: CAP + 1})
    proc = run()
    assert proc.returncode == 1
    assert "no eligible volume" in proc.stderr, proc.stderr
    assert run.cm["excluded_oversize"].splitlines() == [f"{SKIPPED}\t{CAP + 1}"]


def test_an_opt_out_volume_with_the_trim_label_is_no_tier(tmp_path: Path) -> None:
    """A `no-backup` volume over the cap with a Completed backup stays out of all three sets."""
    # A volume joins the trim by its per-job label, never by a group label.
    labels = [
        "recurring-job-group.longhorn.io/no-backup",
        "recurring-job.longhorn.io/trim",
    ]
    run = harness(
        tmp_path,
        [KEPT, SKIPPED],
        actual_sizes={SKIPPED: CAP + 1},
        labels={SKIPPED: labels},
    )
    run()
    assert run.cm["excluded_oversize"] == run.cm["excluded_nopvc"] == ""
    assert run.cm["candidates"].split() == [KEPT]
