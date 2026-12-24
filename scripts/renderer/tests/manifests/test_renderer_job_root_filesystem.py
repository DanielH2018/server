"""The Flux-side Jobs state `readOnlyRootFilesystem: true`, which the rendered corpus lacks."""

import pytest

from lib import yaml_fast
from lib.json_types import as_object, as_object_list
from renderer.renderer_lib.prepull import prepull_files
from renderer.renderer_lib.snapshot import SnapshotClaim, snapshot_files
from renderer.renderer_lib.soak import soak_files

R = "1" * 40


def _snapshot() -> dict[str, str]:
    return snapshot_files(
        "sonarr",
        "1111aaaa",
        {"sonarr-config": SnapshotClaim("media", "sonarr:5")},
        "img:1",
        3,
        600,
        5,
        540,
        {"flux_snapshot.py": "s"},
    )


def _prepull() -> dict[str, str]:
    return prepull_files("app", [({"nodeSelector": {"h": "a"}}, ["app:1"])])


def _soak(tmp_path) -> dict[str, str]:
    files = soak_files(R, ["sonarr"], {"sonarr": {}}, rules=tmp_path)
    return {"job.yaml": files["cluster/soak/job.yaml"]}


@pytest.fixture(params=["snapshot", "prepull", "soak"])
def job_text(request, tmp_path) -> str:
    built = {"snapshot": _snapshot, "prepull": _prepull}.get(request.param)
    files = built() if built else _soak(tmp_path)
    return files["job.yaml"]


def test_every_container_of_a_flux_job_has_a_read_only_root_filesystem(job_text):
    job = as_object(yaml_fast.safe_load(job_text), "job.yaml")
    template = as_object(as_object(job["spec"], "spec")["template"], "template")
    pod = as_object(template["spec"], "pod spec")
    containers = as_object_list(pod["containers"], "containers")
    assert containers
    for container in containers:
        context = as_object(container["securityContext"], "securityContext")
        assert context["readOnlyRootFilesystem"] is True
