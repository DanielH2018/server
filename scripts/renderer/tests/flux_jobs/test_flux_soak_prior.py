"""Which restarts the soak blames on R when the container was crash-looping before R.

The cases follow the failed soak of 2026-11-27: `tft-assistant-crawler` had exited on a rejected
API key for an hour, and R changed only the memory of the web container beside it. Here `app`
crashes and `web` is the other container of the Deployment `authelia-1`.

Run: uv run pytest scripts/renderer/tests/flux_jobs/test_flux_soak_prior.py
"""

import copy

import pytest

from _soak_world import LAST_GOOD, SCRAPE, T0, World, iso, pod, restart, run

NEW, OLD = "authelia-1-rs", "authelia-1-old"
RESTARTED = "container authelia/authelia-1/app restarted after its first Ready"


def _replicaset(name: str, created: float, template: dict) -> dict:
    return {
        "metadata": {"name": name, "creationTimestamp": iso(created)},
        "spec": {"template": template},
    }


@pytest.fixture
def world(monkeypatch):
    """R's new pod restarts, and `app` looped in the old pod, whose template R left alone."""
    monkeypatch.setenv("HOSTNAME", "soak-abc-x1")
    world = World()
    restart(world.pods["authelia"][0], T0 + 100)
    template = {
        "metadata": {"annotations": {"checksum/restart": "1"}},
        "spec": {
            "containers": [
                {"name": "app", "image": "app:1"},
                {"name": "web", "image": "app:1", "resources": {"limits": "256Mi"}},
            ]
        },
    }
    world.replicaset_lists["authelia"] = [
        _replicaset(OLD, T0 - 7200, template),
        _replicaset(NEW, T0 + 5, copy.deepcopy(template)),
    ]
    metric = {"namespace": "authelia", "container": "app", "owner_name": OLD}
    world.loops = [(metric, T0 - 3600)]
    return world


def _new_template(world: World) -> dict:
    return world.replicaset_lists["authelia"][1]["spec"]["template"]


def test_a_loop_older_than_r_passes_and_is_reported_when_r_changed_only_its_sibling(
    world, tmp_path, capsys
):
    _new_template(world)["spec"]["containers"][1]["resources"]["limits"] = "128Mi"
    assert run(world, tmp_path) == (0, "")
    assert (
        f"soak: advisory: authelia: {RESTARTED}, but {OLD} was crash-looping before R\n"
        in capsys.readouterr().err
    )


def test_a_loop_older_than_r_fails_when_r_changed_the_looping_container(
    world, tmp_path, capsys
):
    _new_template(world)["spec"]["containers"][0]["image"] = "app:2"
    assert run(world, tmp_path) == (1, "failed-services: authelia\n")
    assert (
        f"soak: authelia: {RESTARTED}; its old pod was crash-looping too, but R changed its "
        "pod's containers, so the soak cannot tell the two apart\n"
    ) in capsys.readouterr().err


def test_a_loop_passes_when_its_replicaset_is_older_than_prometheuss_oldest_report(
    world, tmp_path
):
    old = world.replicaset_lists["authelia"][0]
    old["metadata"]["creationTimestamp"] = iso(T0 - 41 * 86400)
    assert run(world, tmp_path) == (0, "")


def _began_after_t0(world):
    """R reached the cluster, the old pod began to loop, and R then rolled the workload."""
    metric, _ = world.loops[0]
    world.loops = [(metric, T0 + 2)]


def _old_template_gone(world):
    del world.replicaset_lists["authelia"][0]


def _never_passed(world):
    world.last_good_stores = {LAST_GOOD: [T0 - 3600]}


def _reported_after_the_old_replicaset(world):
    """`last-good` moved to the base just before the ReplicaSet, and its report came after."""
    world.last_good_stores = {
        "last-good@sha256:" + "1" * 64: [T0 - 7200 + SCRAPE],
        LAST_GOOD: [T0 - 7200 + 2 * SCRAPE],
    }


def _no_report(world):
    world.last_good_stores = {}


def _base_unusable(world):
    world.base_verified = False


def _statefulset(world):
    world.pods["authelia"] = [
        pod("authelia", "authelia-1", owner=("StatefulSet", "authelia"))
    ]
    restart(world.pods["authelia"][0], T0 + 100)
    world.loops[0][0]["owner_name"] = "authelia"


@pytest.mark.parametrize(
    ("doubt", "why"),
    [
        (_began_after_t0, "that began after R reached the cluster"),
        (_old_template_gone, "a ReplicaSet that holds its pod template is gone"),
        (_never_passed, "no revision that ran it is known to have passed"),
        (
            _reported_after_the_old_replicaset,
            "no revision that ran it is known to have passed",
        ),
        (_no_report, "no revision that ran it is known to have passed"),
        (_base_unusable, "no last-good revision could be read"),
        (_statefulset, "the soak cannot read a StatefulSet's old pod template"),
    ],
)
def test_a_loop_older_than_r_fails_when_the_soak_cannot_clear_r(
    world, tmp_path, capsys, doubt, why
):
    doubt(world)
    assert run(world, tmp_path) == (1, "failed-services: authelia\n")
    assert (
        f"its old pod was crash-looping too, but {why}, so" in capsys.readouterr().err
    )


@pytest.mark.parametrize(
    "other",
    [{"container": "web"}, {"owner_name": "autheliad-old"}, {"namespace": "media"}],
    ids=["container", "deployment", "namespace"],
)
def test_a_loop_in_another_container_deployment_or_namespace_excuses_nothing(
    world, tmp_path, capsys, other
):
    world.loops[0][0].update(other)
    assert run(world, tmp_path) == (1, "failed-services: authelia\n")
    assert f"soak: authelia: {RESTARTED}\n" in capsys.readouterr().err
