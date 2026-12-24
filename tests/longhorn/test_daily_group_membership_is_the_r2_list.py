"""The volumes the daily RecurringJob backs up are exactly `k3s_longhorn_r2_volumes`.

Two mechanisms decide a volume's backup cadence and target, and neither names the other. The
daily job selects group `default` (the `longhorn-backup` builder's `recurring_jobs`); the label
reconcile job (`longhorn-reconcile`, H1.6) moves the weekly and no-backup lists OUT of `default` and
returns everything else to it, so daily membership is "every `longhorn`-class PVC in neither
list". The r2 list, read by the `longhorn-reconcile` job, decides only which BackupTarget a
volume points at. Today the two sets are identical: the daily tier is the R2 tier and the
weekly tier is the B2 tier (`docs/adr/background/longhorn-backup-tiering.md`). A PVC added to the tree and
routed into no list, or listed under r2 AND weekly, would split them — daily backups landing
on B2's 2,500/day transaction cap is the sixth cap event again. The disjointness and
every-PVC-is-routed halves are asserted by their siblings here; this asserts the identity
that follows from them, and the two structural facts it rests on.

Run: uv run pytest tests/longhorn/test_daily_group_membership_is_the_r2_list.py
"""

import importlib

from _helpers import load_defaults
from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object
from lib.service_tiers import resolved_tier_lists
from test_every_longhorn_pvc_has_a_tier import _longhorn_class_pvcs
from lib.repo_paths import K8S_ROLES, LONGHORN_RECONCILE_ROLE

RECURRING_JOB = "longhorn-recurringjob.yaml"
LEAVES_DEFAULT = ("k3s_longhorn_nobackup_volumes", "k3s_longhorn_weekly_volumes")


def recurring_jobs() -> dict[str, dict]:
    """Every RecurringJob the `longhorn-backup` role renders, by `metadata.name`, out of the RENDER.

    Read from `_setup_render` rather than from the template's text: the cron and the retain
    counts are role defaults, and the weekly tier's seven shards only exist after the
    `{% for %}` runs, so the source carries neither the group names nor the job count.
    """
    docs: list[dict] = [
        as_object(d, RECURRING_JOB)
        for d in yaml_fast.safe_load_all(
            render_role_template("longhorn-backup", RECURRING_JOB)
        )
        if d
    ]
    return {d["metadata"]["name"]: d for d in docs}


def daily_members(declared: set[str], defaults: dict) -> set[str]:
    """Who ends up in group `default` after the reconcile: every PVC not moved out of it."""
    return declared - {v for name in LEAVES_DEFAULT for v in defaults[name]}


def test_daily_group_membership_equals_the_r2_list():
    defaults = resolved_tier_lists(load_defaults(LONGHORN_RECONCILE_ROLE))
    declared = _longhorn_class_pvcs()
    assert len(declared) >= 4
    assert daily_members(declared, defaults) == set(defaults["k3s_longhorn_r2_volumes"])


def test_the_daily_job_selects_the_default_group():
    jobs = recurring_jobs()
    assert jobs["daily-backup"]["spec"]["groups"] == ["default"], (
        "the reconcile below assumes the `default` group"
    )


def test_no_other_recurring_job_claims_the_default_group():
    """Non-vacuity, and the other half of the identity: `default` has ONE claimant.

    The seven `weekly-backup-d<N>` shards are the members this must find. A second job on
    `default` would back every unlisted volume up twice — the daily tier's volumes are the R2
    tier, so the duplicate would be the one landing on B2's transaction cap.
    """
    jobs = recurring_jobs()
    weekly = sorted(name for name in jobs if name.startswith("weekly-backup-d"))
    assert weekly == [f"weekly-backup-d{shard}" for shard in range(7)], weekly
    on_default = sorted(
        name for name, job in jobs.items() if "default" in job["spec"]["groups"]
    )
    assert on_default == ["daily-backup"], on_default


def test_the_reconcile_takes_only_a_longhorn_class_volume_out_of_nobackup(monkeypatch):
    """The script's way out of `no-backup`: only for a `longhorn`-class PVC off the no-backup
    list, to its shard when on the weekly list and to `default` when on neither."""
    monkeypatch.syspath_prepend(str(K8S_ROLES / "longhorn-reconcile" / "files"))
    script = importlib.import_module("longhorn_reconcile")
    tiers = {
        "r2": ["ns/r2-only"],
        "weekly": {"ns/weekly": 2},
        "nobackup": {"ns/listed-out"},
    }
    longhorn_class = {"ns/r2-only", "ns/weekly", "ns/listed-out", "ns/plain"}
    leaving = {"recurring-job-group.longhorn.io/no-backup": "enabled"}

    def groups(claim: str, classes=longhorn_class) -> set[str]:
        after = script.desired_labels(leaving, claim, tiers, classes)
        return {k.removeprefix(script.GROUP_LABEL_PREFIX) for k in after}

    assert groups("ns/plain") == {"default"}
    # The r2 list decides the target, not the group: keying the group on it would let a volume in no
    # list fall out of every backup.
    assert groups("ns/r2-only") == {"default"}
    assert groups("ns/listed-out") == {"no-backup"}
    assert groups("ns/weekly") == {"weekly-backup-d2"}
    # A claim whose class is not `longhorn` never leaves: the class is the intent.
    assert groups("ns/plain", classes=set()) == {"no-backup"}
    assert groups("ns/weekly", classes=set()) == {"no-backup"}


def test_a_pvc_in_no_list_and_a_pvc_in_two_lists_both_break_the_identity():
    defaults = {
        "k3s_longhorn_r2_volumes": ["ns/a"],
        "k3s_longhorn_weekly_volumes": ["ns/b"],
        "k3s_longhorn_nobackup_volumes": ["ns/c"],
    }
    assert daily_members({"ns/a", "ns/b", "ns/c"}, defaults) == {"ns/a"}
    assert daily_members({"ns/a", "ns/b", "ns/c", "ns/d"}, defaults) == {"ns/a", "ns/d"}
    defaults["k3s_longhorn_weekly_volumes"].append("ns/a")
    assert daily_members({"ns/a", "ns/b", "ns/c"}, defaults) == set()
