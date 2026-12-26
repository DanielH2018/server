"""The deletion drill's bundles and verdicts (D6.11, `deletion_drill.py`).

Every verdict is a `_is_clean` / `_is_flagged` pair on fixture JSON, so a verdict that stopped
matching fails its own test. The bundle tests hold the drill to the renderer's writers: the
marker and the Kustomization come from `prune_label.label` and `bundle.flux_files`, and the two
red halves are stripped on revision 1 only.

Run: uv run pytest scripts/renderer/tests/flux_jobs/test_deletion_drill.py
"""

import pytest
from renderer import deletion_drill as drill


def test_the_production_root_keeps_deletion_policy_orphan():
    assert drill.production_root()["spec"]["deletionPolicy"] == "Orphan"


def _meta(name, namespace=None, **extra):
    meta = {"name": name, **extra}
    if namespace:
        meta["namespace"] = namespace
    return meta


def _ks(name, *, ready="True", applied="", message=""):
    return {
        "kind": "Kustomization",
        "metadata": _meta(name, drill.FLUX_NAMESPACE),
        "status": {
            "lastAppliedRevision": applied,
            "conditions": [{"type": "Ready", "status": ready, "message": message}],
        },
    }


def _pvc(name, namespace, *, phase="Bound", terminating=False):
    extra = {"deletionTimestamp": "2026-10-23T00:00:00Z"} if terminating else {}
    return {
        "kind": "PersistentVolumeClaim",
        "metadata": _meta(name, namespace, **extra),
        "status": {"phase": phase},
    }


def _obj(kind, name, namespace=None, terminating=False):
    extra = {"deletionTimestamp": "2026-10-23T00:00:00Z"} if terminating else {}
    return {"kind": kind, "metadata": _meta(name, namespace, **extra)}


def _source(revision, *, ready="True", verified="True", message="", generation=1):
    conditions = [
        {
            "type": "Ready",
            "status": ready,
            "message": message,
            "observedGeneration": generation,
        }
    ]
    if verified:
        conditions.append({"type": "SourceVerified", "status": verified})
    return {
        "kind": "OCIRepository",
        "metadata": _meta(drill.ROOT, drill.FLUX_NAMESPACE, generation=generation),
        "status": {"artifact": {"revision": revision}, "conditions": conditions},
    }


def _revision_1() -> list[dict]:
    return [
        *(_ks(t) for t in drill.TAGS),
        _pvc("data", drill.AS_RENDERED),
        _pvc("data", drill.RED),
        _pvc(drill.KEEP_MARKED, drill.KEEP),
        _pvc(drill.KEEP_UNMARKED, drill.KEEP),
    ]


def _verdict(problems: list[str]) -> bool:
    return not problems


def test_revision_1_is_clean_with_every_tag_ready_and_every_claim_bound():
    assert _verdict(drill.revision_1_problems(_revision_1()))


def test_revision_1_is_flagged_on_an_unready_tag_and_on_a_pending_claim():
    items = _revision_1()
    items[0] = _ks(drill.AS_RENDERED, ready="False", message="health check failed")
    items[6] = _pvc(drill.KEEP_UNMARKED, drill.KEEP, phase="Pending")
    problems = drill.revision_1_problems(items)
    assert len(problems) == 2
    assert "not Ready" in problems[0] and "not Bound" in problems[1]


def _as_rendered(*, deployment: bool, claim=True, terminating=False) -> list[dict]:
    items = [_obj("Namespace", drill.AS_RENDERED)]
    if claim:
        items.append(_pvc("data", drill.AS_RENDERED, terminating=terminating))
    if deployment:
        items.append(_obj("Deployment", "holder", drill.AS_RENDERED))
    return items


def test_as_rendered_is_clean_under_orphan_with_the_deployment_kept():
    assert _verdict(drill.as_rendered_problems(_as_rendered(deployment=True), "Orphan"))


def test_as_rendered_is_clean_under_the_default_with_the_deployment_gone():
    items = _as_rendered(deployment=False)
    assert _verdict(drill.as_rendered_problems(items, "default"))


def test_as_rendered_is_flagged_when_the_policy_and_the_deployment_disagree():
    assert drill.as_rendered_problems(_as_rendered(deployment=False), "Orphan")
    assert drill.as_rendered_problems(_as_rendered(deployment=True), "default")


def test_as_rendered_is_flagged_on_a_lost_claim_and_on_a_terminating_one():
    assert drill.as_rendered_problems(
        _as_rendered(deployment=True, claim=False), "Orphan"
    )
    items = _as_rendered(deployment=True, terminating=True)
    assert drill.as_rendered_problems(items, "Orphan")


def test_as_rendered_is_flagged_on_a_surviving_kustomization():
    items = [*_as_rendered(deployment=True), _ks(drill.AS_RENDERED)]
    assert drill.as_rendered_problems(items, "Orphan")


def test_red_half_is_clean_on_a_gone_or_terminating_claim():
    assert _verdict(drill.red_half_problems([]))
    assert _verdict(
        drill.red_half_problems([_pvc("data", drill.RED, terminating=True)])
    )


def test_red_half_is_flagged_on_a_claim_that_survived():
    problems = drill.red_half_problems([_pvc("data", drill.RED)])
    assert problems and "cannot see a lost one" in problems[0]


def _keep(
    *, marked=True, unmarked_state="gone", applied="drill@sha256:2"
) -> list[dict]:
    items = [
        _source("drill@sha256:2"),
        _ks(drill.KEEP, applied=applied),
    ]
    if marked:
        items.append(_pvc(drill.KEEP_MARKED, drill.KEEP))
    if unmarked_state == "terminating":
        items.append(_pvc(drill.KEEP_UNMARKED, drill.KEEP, terminating=True))
    if unmarked_state == "alive":
        items.append(_pvc(drill.KEEP_UNMARKED, drill.KEEP))
    return items


def test_inventory_prune_is_clean_when_only_the_unmarked_claim_is_lost():
    assert _verdict(drill.inventory_prune_problems(_keep()))
    assert _verdict(drill.inventory_prune_problems(_keep(unmarked_state="terminating")))


@pytest.mark.parametrize(
    "items",
    [
        _keep(marked=False),
        _keep(unmarked_state="alive"),
        _keep(applied="drill@sha256:1"),
    ],
    ids=["marked claim lost", "unmarked claim kept", "revision 2 not applied"],
)
def test_inventory_prune_is_flagged(items):
    assert drill.inventory_prune_problems(items)


def _green(**kw) -> list[dict]:
    revision = kw.pop("revision", "bg@sha256:3")
    items = [
        _source(revision, **kw),
        _ks(drill.KEEP, applied=revision),
        _obj("ConfigMap", drill.BG_MARKER, drill.KEEP),
    ]
    return items


def test_break_glass_is_clean_on_a_verified_applied_bundle():
    assert _verdict(drill.break_glass_problems(_green()))


@pytest.mark.parametrize(
    "items",
    [
        _green(ready="False", message="failed to verify"),
        _green(verified=""),
        _green(revision="drill@sha256:2"),
        _green()[:2],
    ],
    ids=["not ready", "never verified", "wrong bundle", "marker not applied"],
)
def test_break_glass_is_flagged(items):
    assert drill.break_glass_problems(items)


def _red(**kw) -> list[dict]:
    message = kw.pop("message", "failed to verify the signature of the artifact")
    served = kw.pop("served", "bg@sha256:3")
    return [_source(served, ready="False", verified="", message=message, **kw)]


def test_break_glass_red_is_clean_on_a_refusal_that_names_verification():
    assert _verdict(drill.break_glass_red_problems(_red()))


def test_break_glass_red_is_flagged_on_a_transport_failure():
    items = _red(message="http: server gave HTTP response to HTTPS client")
    problems = drill.break_glass_red_problems(items)
    assert problems and "not on verification" in problems[0]


def test_break_glass_red_is_flagged_when_the_red_bundle_was_accepted():
    ready = [
        _source("bg-red@sha256:4"),
        _obj("ConfigMap", drill.BG_RED_MARKER, drill.KEEP),
    ]
    problems = drill.break_glass_red_problems(ready)
    assert len(problems) >= 3


def test_break_glass_red_is_flagged_before_the_source_judged_the_new_spec():
    items = _red()
    items[0]["metadata"]["generation"] = 2
    assert "not yet judged" in drill.break_glass_red_problems(items)[0]


def test_break_glass_red_is_flagged_when_the_green_bundle_is_not_served():
    assert drill.break_glass_red_problems(_red(served=""))
