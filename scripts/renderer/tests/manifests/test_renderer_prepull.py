"""A pre-pull role's `<tag>-prepull`: its Jobs, its edges and its timeout.

The fixture renders n8n, a real role that sets `flux_prepull_timeout`, through the
real CLI with only that tag marked `owner: flux`, so the render holds no other tag.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_prepull.py
"""

import pytest
from _job_census import load, problems

from deploy_tools.bundle_census import report
from lib import yaml_fast
from lib.exit_codes import OK, RENDER_OK
from lib.json_types import as_object, as_object_list
from renderer import homelab_render
from renderer.renderer_lib.digest8 import configmap_digest8, job_spec_digest8
from renderer.renderer_lib.environment import RenderError
from lib.k8s_roles import role_defaults
from renderer.renderer_lib.ordering import Ordering
from renderer.renderer_lib.prepull import (
    BACKOFF_LIMIT,
    SCRIPT,
    SCRIPT_NAME,
    prepull_files,
    targets,
)

TAG = "n8n"


@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    out = tmp_path_factory.mktemp("prepull") / "out"
    assert (
        homelab_render.cluster(
            out, [TAG], ordering=lambda: Ordering(deps={"traefik": []})
        )
        == RENDER_OK
    )
    return out


def _kustomizations(out) -> dict[str, dict]:
    docs: list[dict] = as_object_list(
        list(yaml_fast.safe_load_all((out / "flux" / f"{TAG}.yaml").read_text())),
        f"{TAG}.yaml",
    )
    return {doc["metadata"]["name"]: doc for doc in docs}


def _depends(doc: dict) -> list[str]:
    return [e["name"] for e in doc["spec"].get("dependsOn", [])]


def test_the_tag_waits_on_its_prepull_and_its_snapshot_side_by_side(rendered):
    docs = _kustomizations(rendered)
    assert {f"{TAG}-snapshot", f"{TAG}-prepull"} <= docs.keys()
    assert _depends(docs[TAG]) == [
        "cluster-vars",
        f"{TAG}-prepull",
        f"{TAG}-snapshot",
        "traefik",
    ]
    # Siblings, never a chain, so the critical path is the longer of the two.
    assert f"{TAG}-prepull" not in _depends(docs[f"{TAG}-snapshot"])
    assert f"{TAG}-snapshot" not in _depends(docs[f"{TAG}-prepull"])
    own = role_defaults([TAG])[0][TAG]
    assert docs[f"{TAG}-prepull"]["spec"]["timeout"] == own.prepull_timeout


def _objects(out, kind: str) -> list[tuple[str, str]]:
    """Each object in `cluster/<TAG>-<kind>/` as its kind and name."""
    paths = sorted((out / "cluster" / f"{TAG}-{kind}").glob("*.yaml"))
    assert len(paths) >= 2
    docs: list[dict] = [
        as_object(doc, path.name)
        for path in paths
        if path.name != "kustomization.yaml"
        for doc in yaml_fast.safe_load_all(path.read_text())
        if doc
    ]
    return [(doc["kind"], doc["metadata"]["name"]) for doc in docs]


def _not_tag_scoped(objects: list[tuple[str, str]], prefix: str) -> list[str]:
    """Each name in `objects` that is neither `prefix` nor starts with `prefix-`."""
    return [
        name
        for _, name in objects
        if name != prefix and not name.startswith(f"{prefix}-")
    ]


def test_every_snapshot_and_prepull_object_is_tag_scoped(rendered):
    # The default deletion policy on both kinds relies on no other tag adopting these names.
    snapshot = _objects(rendered, "snapshot")
    prepull = _objects(rendered, "prepull")
    assert {"ClusterRole", "ClusterRoleBinding", "ConfigMap", "Job"} <= {
        kind for kind, _ in snapshot
    }
    assert {"ConfigMap", "Job"} <= {kind for kind, _ in prepull}
    assert _not_tag_scoped(snapshot, f"snapshot-{TAG}") == []
    assert _not_tag_scoped(prepull, f"prepull-{TAG}") == []


def test_a_snapshot_object_named_for_no_tag_is_flagged():
    objects = [("ClusterRole", "snapshot-shared"), ("Job", f"snapshot-{TAG}-0a1b2c3d")]
    assert _not_tag_scoped(objects, f"snapshot-{TAG}") == ["snapshot-shared"]


def test_the_job_sets_no_deadline_so_a_slow_pull_never_fails_it(rendered):
    """A failed Job is never re-run under its name, so a deadline would wedge `<tag>`."""
    text = (rendered / "cluster" / f"{TAG}-prepull" / "job.yaml").read_text()
    job: dict = as_object(yaml_fast.safe_load(text), "job.yaml")
    assert "activeDeadlineSeconds" not in job["spec"]


def _retries(job: dict) -> bool:
    spec = job["spec"]
    return spec.get("backoffLimit", 0) > 0 or bool(spec.get("podFailurePolicy"))


def test_the_job_retries_a_failed_pod_and_the_census_admits_it(rendered):
    """An evicted or interrupted Pod must not leave a Failed Job that wedges `<tag>`."""
    text = (rendered / "cluster" / f"{TAG}-prepull" / "job.yaml").read_text()
    assert _retries(as_object(yaml_fast.safe_load(text), "job.yaml"))
    assert problems(load(rendered)) == []


def test_the_prepull_directory_passes_the_job_census_and_check_bundle(rendered):
    assert problems(load(rendered)) == []
    assert report(rendered, [TAG]) == OK


def _deployment(spec: str) -> dict[str, str]:
    head = "kind: Deployment\nmetadata:\n  name: app\nspec:\n  template:\n    spec:\n"
    return {"deployment.yaml": head + spec}


PINNED = (
    "      affinity:\n        nodeAffinity:\n"
    "          requiredDuringSchedulingIgnoredDuringExecution:\n"
    "            nodeSelectorTerms:\n"
    "              - matchExpressions:\n"
    "                  - {key: kubernetes.io/hostname, operator: In, values: [a, b]}\n"
    "      initContainers:\n        - {name: init, image: 'init:0'}\n"
    "      containers:\n        - {name: app, image: 'app:1'}\n"
    "        - {name: side, image: 'side:2'}\n"
)


SELECTED = (
    "      nodeSelector: {kubernetes.io/hostname: c}\n"
    "      tolerations: [{key: gpu, operator: Exists}]\n"
    "      affinity:\n        podAntiAffinity: {}\n"
    "      containers:\n        - {name: other, image: 'other:3'}\n"
)


def test_each_distinct_placement_gets_a_job_pulling_each_of_its_images():
    files = _deployment(PINNED) | {
        "other.yaml": _deployment(SELECTED)["deployment.yaml"]
    }
    pulls = targets("app", files)
    assert [images for _, images in pulls] == [
        ["init:0", "app:1", "side:2"],
        ["other:3"],
    ]
    text = prepull_files("app", pulls)["job.yaml"]
    # Containers sharing one command list would dump as a YAML anchor and its aliases.
    assert "&id" not in text
    jobs: list[dict] = as_object_list(list(yaml_fast.safe_load_all(text)), "job.yaml")
    specs = [j["spec"]["template"]["spec"] for j in jobs]
    assert specs[0]["affinity"]["nodeAffinity"][
        "requiredDuringSchedulingIgnoredDuringExecution"
    ]
    assert specs[1]["nodeSelector"] == {"kubernetes.io/hostname": "c"}
    assert specs[1]["tolerations"] == [{"key": "gpu", "operator": "Exists"}]
    # A copied anti-affinity would repel the Job from the node it should pull onto.
    assert "affinity" not in specs[1]


@pytest.mark.parametrize(
    ("script", "kind", "backoff", "rows"),
    [
        pytest.param(SCRIPT, "prepull", BACKOFF_LIMIT, set(), id="as-rendered"),
        # The helper row reads no shell, so a byte-identical script is all that stops a
        # pre-pull from opening a connection.
        pytest.param(
            SCRIPT + "wget -qO- http://n8n:5678/\n",
            "prepull",
            BACKOFF_LIMIT,
            {"delivery"},
            id="another-shell-script",
        ),
        # A verify Job takes a backoff of 0 and may run no shell script at all.
        pytest.param(
            SCRIPT,
            "verify",
            BACKOFF_LIMIT,
            {"backoff", "delivery"},
            id="a-verify-job-running-it",
        ),
        pytest.param(SCRIPT, "prepull", 0, {"backoff"}, id="a-pull-that-cannot-retry"),
    ],
)
def test_the_job_census_admits_only_the_rendered_prepull(script, kind, backoff, rows):
    files = prepull_files("app", [({"nodeSelector": {"h": "a"}}, ["app:1"])])
    configmap: dict = as_object(
        yaml_fast.safe_load(files["configmap.yaml"]), "configmap.yaml"
    )
    job: dict = as_object(yaml_fast.safe_load(files["job.yaml"]), "job.yaml")
    [container] = job["spec"]["template"]["spec"]["containers"]
    assert container["command"] == ["sh", f"/opt/prepull/{SCRIPT_NAME}"]
    configmap["data"][SCRIPT_NAME] = script
    configmap["metadata"]["name"] = f"prepull-app-{configmap_digest8(configmap)}"
    job["metadata"]["annotations"]["homelab/job-kind"] = kind
    job["spec"]["backoffLimit"] = backoff
    job["spec"]["template"]["spec"]["volumes"][0]["configMap"]["name"] = configmap[
        "metadata"
    ]["name"]
    job["metadata"]["name"] = f"prepull-app-{job_spec_digest8(job)}"
    found = problems({f"app-{kind}": [job, configmap]})
    assert {line.split(":", 1)[0] for line in found} == rows


def _job_name(image: str) -> str:
    text = prepull_files("app", [({"nodeSelector": {"h": "a"}}, [image])])["job.yaml"]
    job: dict = as_object(yaml_fast.safe_load(text), "job.yaml")
    return job["metadata"]["name"]


def test_the_job_name_moves_with_the_image_and_holds_without_it():
    assert _job_name("app:1") == _job_name("app:1")
    assert _job_name("app:1") != _job_name("app:2")


@pytest.mark.parametrize(
    ("files", "message"),
    [
        (
            _deployment("      containers:\n        - {name: app, image: 'app:1'}\n"),
            "names no node",
        ),
        (
            {"configmap.yaml": "kind: ConfigMap\nmetadata:\n  name: x\n"},
            "no Deployment",
        ),
    ],
)
def test_a_render_the_prepull_cannot_place_fails(files, message):
    with pytest.raises(RenderError, match=message):
        targets("app", files)


UNPLACED = "      containers:\n        - {name: lone, image: 'lone:4'}\n"


def _named(name: str, spec: str) -> str:
    return _deployment(spec)["deployment.yaml"].replace("name: app", f"name: {name}", 1)


def test_a_scoped_prepull_pulls_for_the_named_workloads_alone():
    """An unplaced workload outside the scope neither fails the render nor joins the Job."""
    files = {"a.yaml": _named("app", PINNED), "b.yaml": _named("lone", UNPLACED)}
    with pytest.raises(RenderError, match="names no node"):
        targets("app", files)
    [(_, images)] = targets("app", files, ("app",))
    assert images == ["init:0", "app:1", "side:2"]


def test_a_scoped_prepull_naming_a_workload_the_render_lacks_fails():
    with pytest.raises(RenderError, match="names grafna, which"):
        targets("app", _deployment(PINNED), ("app", "grafna"))


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (
            "flux_prepull_timeout: 600s\nflux_prepull_workloads: grafana\n",
            "not a non-empty",
        ),
        ("flux_prepull_timeout: 600s\nflux_prepull_workloads: []\n", "not a non-empty"),
        ("flux_prepull_workloads: [grafana]\n", "no flux_prepull_timeout"),
        *(
            (f"flux_prepull_timeout: {value}\n", "app's flux_prepull_timeout")
            for value in ('"{{ pull_budget }}"', "3600", '""')
        ),
    ],
)
def test_a_prepull_scope_or_timeout_that_cannot_apply_is_a_problem(
    tmp_path, text, problem
):
    defaults = tmp_path / "app" / "defaults"
    defaults.mkdir(parents=True)
    (defaults / "main.yml").write_text(text)
    found, problems = role_defaults(["app"], tmp_path)
    assert found == {}
    [line] = problems
    assert problem in line
