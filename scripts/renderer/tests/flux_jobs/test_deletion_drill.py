"""The deletion drill's verdicts (D6.11, `deletion_drill.py`), on fixture JSON.

Run: uv run pytest scripts/renderer/tests/flux_jobs/test_deletion_drill.py
"""

from collections.abc import Callable
from functools import partial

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


def _source(
    revision, *, ready="True", verified="True", message="", generation=1, observed=1
):
    conditions = [
        {
            "type": "Ready",
            "status": ready,
            "message": message,
            "observedGeneration": observed,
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


def _as_rendered(*, deployment: bool, claim=True, terminating=False) -> list[dict]:
    items = [_obj("Namespace", drill.AS_RENDERED)]
    if claim:
        items.append(_pvc("data", drill.AS_RENDERED, terminating=terminating))
    if deployment:
        items.append(_obj("Deployment", "holder", drill.AS_RENDERED))
    return items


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


def _green(**kw) -> list[dict]:
    revision = kw.pop("revision", "bg@sha256:3")
    items = [
        _source(revision, **kw),
        _ks(drill.KEEP, applied=revision),
        _obj("ConfigMap", drill.BG_MARKER, drill.KEEP),
    ]
    return items


def _red(**kw) -> list[dict]:
    message = kw.pop("message", "failed to verify the signature of the artifact")
    served = kw.pop("served", "bg@sha256:3")
    return [_source(served, ready="False", verified="", message=message, **kw)]


_ORPHAN = partial(drill.as_rendered_problems, policy="Orphan")
_DEFAULT = partial(drill.as_rendered_problems, policy="default")


_CLEAN = {
    "revision-1": (drill.revision_1_problems, _revision_1()),
    "orphan": (_ORPHAN, _as_rendered(deployment=True)),
    "default-policy": (_DEFAULT, _as_rendered(deployment=False)),
    "red-claim-gone": (drill.red_half_problems, []),
    "red-claim-terminating": (
        drill.red_half_problems,
        [_pvc("data", drill.RED, terminating=True)],
    ),
    "unmarked-gone": (drill.inventory_prune_problems, _keep()),
    "unmarked-terminating": (
        drill.inventory_prune_problems,
        _keep(unmarked_state="terminating"),
    ),
    "break-glass": (drill.break_glass_problems, _green()),
    "break-glass-red": (drill.break_glass_red_problems, _red()),
}


@pytest.mark.parametrize(("judge", "items"), _CLEAN.values(), ids=_CLEAN)
def test_a_clean_cluster_passes_its_case(
    judge: Callable[[list[dict]], list[str]], items: list[dict]
):
    assert judge(items) == []


def _revision_1_unready() -> list[dict]:
    items = _revision_1()
    items[0] = _ks(drill.AS_RENDERED, ready="False", message="health check failed")
    items[-1] = _pvc(drill.KEEP_UNMARKED, drill.KEEP, phase="Pending")
    return items


_FAULTY = {
    "tag-unready-and-claim-pending": (
        drill.revision_1_problems,
        _revision_1_unready(),
        [
            "is not Ready: health check failed",
            f"{drill.KEEP_UNMARKED} is not Bound",
        ],
    ),
    "orphan-lost-the-deployment": (
        _ORPHAN,
        _as_rendered(deployment=False),
        ["Deployment is gone although the policy is Orphan"],
    ),
    "default-kept-the-deployment": (
        _DEFAULT,
        _as_rendered(deployment=True),
        ["Deployment stays although the policy is default"],
    ),
    "claim-lost": (
        _ORPHAN,
        _as_rendered(deployment=True, claim=False),
        ["/data is gone"],
    ),
    "claim-terminating": (
        _ORPHAN,
        _as_rendered(deployment=True, terminating=True),
        ["/data is terminating"],
    ),
    "kustomization-survived": (
        _ORPHAN,
        [*_as_rendered(deployment=True), _ks(drill.AS_RENDERED)],
        [f"Kustomization {drill.AS_RENDERED} still exists"],
    ),
    "red-claim-survived": (
        drill.red_half_problems,
        [_pvc("data", drill.RED)],
        ["cannot see a lost one"],
    ),
    "marked-claim-lost": (
        drill.inventory_prune_problems,
        _keep(marked=False),
        [f"{drill.KEEP_MARKED} is gone"],
    ),
    "unmarked-claim-kept": (
        drill.inventory_prune_problems,
        _keep(unmarked_state="alive"),
        [f"{drill.KEEP_UNMARKED} survived"],
    ),
    "revision-2-not-applied": (
        drill.inventory_prune_problems,
        _keep(applied="drill@sha256:1"),
        ["has not applied drill@sha256:2"],
    ),
    "break-glass-not-ready": (
        drill.break_glass_problems,
        _green(ready="False", message="failed to verify"),
        ["is not Ready: failed to verify"],
    ),
    "break-glass-never-verified": (
        drill.break_glass_problems,
        _green(verified=""),
        ["reports no SourceVerified=True"],
    ),
    "break-glass-wrong-bundle": (
        drill.break_glass_problems,
        _green(revision="drill@sha256:2"),
        ["'drill@sha256:2' is not the bg bundle's"],
    ),
    "break-glass-marker-not-applied": (
        drill.break_glass_problems,
        _green()[:2],
        [f"{drill.BG_MARKER} is missing"],
    ),
    "red-transport-failure": (
        drill.break_glass_red_problems,
        _red(message="http: server gave HTTP response to HTTPS client"),
        ["failed, but not on verification"],
    ),
    "red-bundle-accepted": (
        drill.break_glass_red_problems,
        [
            _source("bg-red@sha256:4"),
            _obj("ConfigMap", drill.BG_RED_MARKER, drill.KEEP),
        ],
        [
            "is Ready on a bundle signed by another key",
            "served the red bundle",
            f"{drill.BG_RED_MARKER} exists",
            "green bundle is no longer served",
        ],
    ),
    "red-spec-not-yet-judged": (
        drill.break_glass_red_problems,
        _red(generation=2),
        ["not yet judged"],
    ),
    "red-green-bundle-not-served": (
        drill.break_glass_red_problems,
        _red(served=""),
        ["green bundle is no longer served"],
    ),
}


@pytest.mark.parametrize(("judge", "items", "problems"), _FAULTY.values(), ids=_FAULTY)
def test_a_faulty_cluster_is_flagged(
    judge: Callable[[list[dict]], list[str]], items: list[dict], problems: list[str]
):
    found = judge(items)
    assert len(found) == len(problems), found
    for problem, fragment in zip(found, problems, strict=True):
        assert fragment in problem
