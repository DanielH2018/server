"""pihole's sibling guard in the role-owned kind that applies before `pihole` (#5719).

These tests render the role and check that the guard renders into `pihole-precheck` and holds
`pihole` for longer than its own deadline. They also check the break-glass,
`pihole_k8s_sibling_guard: false` (#5740). The guard's script and its naming are covered in test_pihole_sibling_guard.py.

Run: uv run pytest k8s/roles/pihole/tests/test_pihole_precheck.py
"""

import re

from _role_copy import manifest_docs, render_role
from renderer.renderer_lib.bundle import bundle_files
from renderer.renderer_lib.ordering import Ordering

TAG = "pihole"


def _jobs(files: dict[str, str]) -> list[dict]:
    return [doc for doc in manifest_docs(files) if doc["kind"] == "Job"]


def _seconds(duration: str) -> int:
    match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", duration)
    assert match, f"{duration!r} is not a duration of h, m and s"
    hours, minutes, secs = match.groups()
    return int(hours or 0) * 3600 + int(minutes or 0) * 60 + int(secs or 0)


PRECHECK = f"{TAG}-precheck"


def test_pihole_waits_on_the_guard_for_longer_than_its_deadline():
    """A failing guard holds instance 1: `pihole` depends on `pihole-precheck`."""
    # fact: k8s/roles/pihole/CLAUDE.md#The sibling guard and its break-glass
    directories = render_role(TAG).directories()
    assert PRECHECK in directories, f"the role copy renders no {PRECHECK}"
    files = bundle_files(
        directories, {}, [TAG], "300s", {}, ordering=Ordering(deps={"traefik": []})
    )
    docs = {
        doc["metadata"]["name"]: doc
        for doc in manifest_docs({"flux": files[f"flux/{TAG}.yaml"]})
    }
    assert PRECHECK in docs, f"flux/{TAG}.yaml holds no {PRECHECK}"
    assert {"name": PRECHECK} in docs[TAG]["spec"]["dependsOn"]
    assert {"name": TAG} in docs[f"{TAG}-deferred"]["spec"]["dependsOn"]
    (job,) = _jobs(directories[PRECHECK])
    deadline = job["spec"]["activeDeadlineSeconds"]
    assert _seconds(docs[PRECHECK]["spec"]["timeout"]) > deadline


def test_the_break_glass_renders_no_guard_and_leaves_pihole_unheld():
    """With the switch false the Job and its script are gone, and `pihole` still waits on the tag."""
    # fact: k8s/roles/pihole/CLAUDE.md#The sibling guard and its break-glass
    directories = render_role(TAG, {"pihole_k8s_sibling_guard": False}).directories()
    docs = manifest_docs(directories[PRECHECK])
    assert _jobs(directories[PRECHECK]) == []
    assert "ConfigMap" not in {doc["kind"] for doc in docs}
    assert not any(
        "pihole-sibling-guard-" in text for text in directories[PRECHECK].values()
    )
    # The RBAC stays, so the restore revision changes nothing but the Job.
    assert sorted(doc["kind"] for doc in docs) == [
        "Role",
        "RoleBinding",
        "ServiceAccount",
    ]
    files = bundle_files(
        directories, {}, [TAG], "300s", {}, ordering=Ordering(deps={"traefik": []})
    )
    flux = {
        doc["metadata"]["name"]: doc
        for doc in manifest_docs({"flux": files[f"flux/{TAG}.yaml"]})
    }
    assert {"name": PRECHECK} in flux[TAG]["spec"]["dependsOn"]
