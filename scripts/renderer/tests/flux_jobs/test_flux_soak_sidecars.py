"""The soak Job's restart legs over a pod with a native sidecar and a plain init container.

A native sidecar is an initContainer with `restartPolicy: Always`: kubelet reports it under
`initContainerStatuses` and kube-state-metrics as `kube_pod_init_container_*`. Its restarts
count like a container's; a plain init container's retries happen before the pod starts and
never count (#7804).

Run: uv run pytest scripts/renderer/tests/flux_jobs/test_flux_soak_sidecars.py
"""

import pytest

from _soak_world import T0, World, iso, pod, run

SIDECAR, PLAIN = "ghcr-resume", "setup"


@pytest.fixture
def world(world):
    p = pod("authelia", "authelia-1")
    p["spec"] = {
        "initContainers": [
            {"name": PLAIN},
            {"name": SIDECAR, "restartPolicy": "Always"},
        ],
        "containers": [{"name": "app"}],
    }
    p["status"]["initContainerStatuses"] = [
        {"name": PLAIN, "restartCount": 0, "lastState": {}},
        {"name": SIDECAR, "restartCount": 0, "lastState": {}},
    ]
    world.pods["authelia"] = [p]
    _serve_init_container_series(world)
    return world


def _serve_init_container_series(world: World) -> None:
    """Answer kube-state-metrics' init-container restarts as `World` answers the containers'."""
    answer = world.query

    def query(promql, at):
        if not promql.startswith("kube_pod_init_container_status_restarts_total"):
            return answer(promql, at)
        return [
            {**s, "metric": {**s["metric"], "container": name}}
            for s in answer(promql.replace("_init_container_", "_container_"), at)
            for name in (PLAIN, SIDECAR)
        ]

    world.query = query


def restart_init(world: World, name: str, at: float) -> None:
    for status in world.pods["authelia"][0]["status"]["initContainerStatuses"]:
        if status["name"] == name:
            status["restartCount"] += 1
            status["lastState"] = {"terminated": {"finishedAt": iso(at)}}


def test_a_sidecar_restart_during_the_wait_fails(world, tmp_path, capsys):
    world.on_sleep = lambda w: restart_init(w, SIDECAR, T0 + 20)
    assert run(world, tmp_path) == (1, "failed-services: authelia\n")
    assert f"{SIDECAR} restarted during the soak" in capsys.readouterr().err


def test_a_plain_init_containers_retries_never_count_beside_a_sidecars_restart(
    world, tmp_path, capsys
):
    restart_init(world, PLAIN, T0 + 100)
    restart_init(world, SIDECAR, T0 + 100)
    world.on_sleep = lambda w: restart_init(w, PLAIN, T0 + 20)
    assert run(world, tmp_path) == (1, "failed-services: authelia\n")
    failures = [
        line for line in capsys.readouterr().err.splitlines() if "authelia/" in line
    ]
    assert any(f"/{SIDECAR}" in line for line in failures)
    assert not any(f"/{PLAIN}" in line for line in failures)


def test_a_sidecar_restart_reads_its_init_container_series_not_a_scrape_gap(
    world, tmp_path, capsys
):
    restart_init(world, SIDECAR, T0 + 100)
    assert run(world, tmp_path) == (1, "failed-services: authelia\n")
    err = capsys.readouterr().err
    assert f"authelia/authelia-1/{SIDECAR} restarted after its first Ready" in err
    assert "scrape gap" not in err
