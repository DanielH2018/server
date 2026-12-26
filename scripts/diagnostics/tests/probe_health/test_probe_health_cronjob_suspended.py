"""`probe.py health` passes a CronJob that its manifest suspends on purpose, and fails one that is not.

The restore drill shipped `suspend: true` until its unsuspend PR (H2.3e). A suspended CronJob
fires no Job, so the gate read it as "no evidence it has ever run". The intent is in the rendered
manifest, so the gate passes a live-suspended CronJob only when the role's own render also says
`suspend: true`. A CronJob suspended live whose manifest says it should run is drift and fails.
No role in the tree declares `suspend: true` since H2.3e, so the real-render test sets it on the
drill's rendered CronJob document.

Run: uv run pytest scripts/diagnostics/tests/probe_health/test_probe_health_cronjob_suspended.py
"""

import copy

from diagnostics.probe_lib import health
from diagnostics.probe_lib.health_cronjob import (
    FluxRevision,
    declared_suspended,
    format_suspended,
)
from diagnostics.probe_lib.health_render import rendered_docs
from _probe_health_fixtures import NOW, QUIET, current_checkout, fake_kubectl

NAME = "homelab/longhorn-restore-drill"


def _cronjob(suspend):
    spec = {"schedule": "10 4 * * *"}
    if suspend is not None:
        spec["suspend"] = suspend
    return {"metadata": {"name": "longhorn-restore-drill"}, "spec": spec}


def _role_health(cronjob, declared):
    checked = [
        (
            "homelab",
            "longhorn-restore-drill",
            cronjob,
            None,
            None,
            FluxRevision(None, None),
        )
    ]
    return health.format_role_cronjob_health(
        "longhorn-restore-drill", checked, NOW, declared
    )


def test_a_cronjob_suspended_live_and_in_the_manifest_passes():
    text, code = _role_health(_cronjob(True), frozenset({NAME}))
    assert code == 0, text
    assert f"{NAME}: suspended; nothing to gate until it is unsuspended" in text


def test_an_unsuspended_cronjob_with_no_job_still_fails_the_gate():
    for suspend in (False, None):
        text, code = _role_health(_cronjob(suspend), frozenset({NAME}))
        assert code == 1, text
        assert "no Job found" in text


def test_a_missing_cronjob_is_not_a_suspended_one():
    assert format_suspended(NAME, None, frozenset({NAME})) is None
    text, code = _role_health(None, frozenset({NAME}))
    assert code == 1 and "no CronJob" in text


def _suspended(docs):
    """`docs` with every CronJob set to `suspend: true`, the way a suspending manifest renders."""
    docs = copy.deepcopy(docs)
    for doc in docs:
        if doc.get("kind") == "CronJob":
            doc["spec"]["suspend"] = True
    return docs


def test_the_restore_drills_render_runs_and_a_suspending_render_names_its_cronjob():
    """Non-vacuity on the real tree: the named member is the drill's own CronJob."""
    docs = rendered_docs("longhorn-restore-drill")
    reconcile_docs = rendered_docs("longhorn-reconcile")
    assert docs is not None and reconcile_docs is not None
    assert declared_suspended(docs, "homelab") == frozenset()
    assert declared_suspended(_suspended(docs), "homelab") == frozenset({NAME})
    reconcile = declared_suspended(reconcile_docs, "longhorn-system")
    assert reconcile == frozenset()


def test_run_health_fails_the_drill_suspended_live_when_its_render_runs(capsys):
    code = health.run_health(
        "longhorn-restore-drill",
        cluster="prod",
        served="prod",
        tools=fake_kubectl(lambda args: _cronjob(True) if "cronjob" in args else None),
        prom=QUIET,
        stale_reason=current_checkout,
    )
    assert code == 1
    assert "does not declare `suspend: true`" in capsys.readouterr().out
