"""A pre-pull role's `<tag>-prepull`: its Jobs, its edges and its timeout.

The fixture renders code-server, a real role that sets `flux_prepull_timeout`, through the
real CLI with only that tag marked `owner: flux`, so the render holds no other tag.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_prepull.py
"""

import pytest
from _job_census import load, problems

from deploy_tools.bundle_census import prepull_tags, report
from lib import yaml_fast
from lib.exit_codes import OK, RENDER_OK
from lib.json_types import as_object, as_object_list
from renderer import homelab_render
from renderer.renderer_lib.bundle import CLUSTER_VARS_FILE
from renderer.renderer_lib.digest8 import configmap_digest8, job_spec_digest8
from renderer.renderer_lib.environment import RenderError
from lib.k8s_roles import role_defaults
from renderer.renderer_lib.ordering import Ordering
from renderer.renderer_lib.prepull import SCRIPT, SCRIPT_NAME, prepull_files, targets

DOTENV = "peanut_password=ENC[AES256_GCM,data:eA==,iv:aQ==,tag:dA==,type:str]\n"
TAG = "code-server"


def _render(tmp_path):
    cluster_file = tmp_path / CLUSTER_VARS_FILE
    cluster_file.write_text(DOTENV)
    out = tmp_path / "out"
    code = homelab_render.cluster(
        out,
        [TAG],
        None,
        cluster_file=cluster_file,
        ordering=Ordering,
    )
    assert code == RENDER_OK
    return out


@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    return _render(tmp_path_factory.mktemp("prepull"))


def _kustomizations(out) -> dict[str, dict]:
    docs: list[dict] = as_object_list(
        list(yaml_fast.safe_load_all((out / "flux" / f"{TAG}.yaml").read_text())),
        f"{TAG}.yaml",
    )
    return {doc["metadata"]["name"]: doc for doc in docs}


def _depends(doc: dict) -> list[str]:
    return [e["name"] for e in doc["spec"].get("dependsOn", [])]


def _pod_spec(path) -> dict:
    docs: list[dict] = as_object_list(
        list(yaml_fast.safe_load_all(path.read_text())), path.name
    )
    return next(d for d in docs if d.get("kind") in ("Deployment", "Job"))["spec"][
        "template"
    ]["spec"]


def test_the_tag_waits_on_its_prepull_and_its_snapshot_side_by_side(rendered):
    docs = _kustomizations(rendered)
    assert list(docs) == [TAG, f"{TAG}-snapshot", f"{TAG}-prepull"]
    assert _depends(docs[TAG]) == ["cluster-vars", f"{TAG}-prepull", f"{TAG}-snapshot"]
    # Siblings, never a chain, so the critical path is the longer of the two.
    assert f"{TAG}-prepull" not in _depends(docs[f"{TAG}-snapshot"])
    assert f"{TAG}-snapshot" not in _depends(docs[f"{TAG}-prepull"])


def test_the_prepull_kustomization_takes_the_roles_prepull_timeout(rendered):
    docs = _kustomizations(rendered)
    assert docs[f"{TAG}-prepull"]["spec"]["timeout"] == "4500s"
    assert docs[f"{TAG}-snapshot"]["spec"]["timeout"] == "600s"


def _objects(out, kind: str) -> list[tuple[str, str]]:
    """Each object in `cluster/<TAG>-<kind>/` as its kind and name."""
    docs: list[dict] = [
        as_object(doc, path.name)
        for path in sorted((out / "cluster" / f"{TAG}-{kind}").glob("*.yaml"))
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


def test_the_job_pulls_the_deployments_ghcr_ref_under_its_placement(rendered):
    deployment = _pod_spec(rendered / "cluster" / TAG / "deployment.yaml")
    job = _pod_spec(rendered / "cluster" / f"{TAG}-prepull" / "job.yaml")
    # The preference, not a pin: with daniel-box cordoned, the Job follows the pod's
    # placement to the other node instead of waiting on daniel-box.
    assert job["affinity"] == deployment["affinity"]
    assert "nodeSelector" not in job
    # The init container and the server run one image, so the Job pulls it once.
    [container] = job["containers"]
    assert container["image"] == deployment["containers"][0]["image"]
    assert container["image"].startswith("ghcr.io/")
    assert container["imagePullPolicy"] == "IfNotPresent"
    # `sh`, not `python3`: n8n's image and the runners' alpine init container lack python3.
    assert container["command"] == ["sh", "/opt/prepull/prepull.sh"]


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


def test_the_census_refuses_a_prepull_job_that_cannot_retry():
    files = prepull_files("app", [({"nodeSelector": {"h": "a"}}, ["app:1"])])
    configmap: dict = as_object(
        yaml_fast.safe_load(files["configmap.yaml"]), "configmap.yaml"
    )
    job: dict = as_object(yaml_fast.safe_load(files["job.yaml"]), "job.yaml")
    job["spec"]["backoffLimit"] = 0
    job["spec"].pop("podFailurePolicy", None)
    job["metadata"]["name"] = f"prepull-app-{job_spec_digest8(job)}"
    rows = {
        line.split(":", 1)[0] for line in problems({"app-prepull": [job, configmap]})
    }
    assert rows, "the census admits a prepull Job that cannot retry a failed Pod"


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
    "      initContainers:\n        - {name: init, image: 'app:1'}\n"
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
    assert [images for _, images in pulls] == [["app:1", "side:2"], ["other:3"]]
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


def _census_rows(script: str = SCRIPT, kind: str = "prepull") -> set[str]:
    """The Job census rows a rendered pre-pull fails once its script and kind are swapped."""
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
    job["spec"]["template"]["spec"]["volumes"][0]["configMap"]["name"] = configmap[
        "metadata"
    ]["name"]
    job["metadata"]["name"] = f"prepull-app-{job_spec_digest8(job)}"
    bundle = {f"app-{'prepull' if kind == 'prepull' else 'verify'}": [job, configmap]}
    return {line.split(":", 1)[0] for line in problems(bundle)}


def test_the_rendered_shell_no_op_passes_the_job_census():
    assert _census_rows() == set()


def test_a_prepull_shell_script_other_than_the_renderers_is_flagged():
    # The helper row reads no shell, so a byte-identical script is all that stops a
    # pre-pull from opening a connection.
    assert _census_rows(script=SCRIPT + "wget -qO- http://n8n:5678/\n") == {"delivery"}


def test_a_verify_job_running_the_shell_no_op_is_flagged():
    # The backoff row fires too: a verify Job takes 0 and a pre-pull 3.
    assert _census_rows(kind="verify") == {"backoff", "delivery"}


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


def test_the_prepull_tags_are_the_roles_that_set_a_prepull_timeout():
    """Named members: code-server sets `flux_prepull_timeout`, and bento-pdf does not."""
    assert prepull_tags(["bento-pdf", "code-server"]) == ({"code-server"}, [])


@pytest.mark.parametrize("value", ['"{{ pull_budget }}"', "3600", '""'])
def test_a_prepull_timeout_that_is_not_a_literal_duration_is_a_problem(tmp_path, value):
    defaults = tmp_path / "app" / "defaults"
    defaults.mkdir(parents=True)
    (defaults / "main.yml").write_text(f"flux_prepull_timeout: {value}\n")
    found, problems = role_defaults(["app"], tmp_path)
    assert found == {}
    assert len(problems) == 1 and problems[0].startswith("app's flux_prepull_timeout")


UNPLACED = "      containers:\n        - {name: lone, image: 'lone:4'}\n"


def _named(name: str, spec: str) -> str:
    return _deployment(spec)["deployment.yaml"].replace("name: app", f"name: {name}", 1)


def test_a_scoped_prepull_pulls_for_the_named_workloads_alone():
    """An unplaced workload outside the scope neither fails the render nor joins the Job."""
    files = {"a.yaml": _named("app", PINNED), "b.yaml": _named("lone", UNPLACED)}
    with pytest.raises(RenderError, match="names no node"):
        targets("app", files)
    [(_, images)] = targets("app", files, ("app",))
    assert images == ["app:1", "side:2"]


def test_a_scoped_prepull_naming_a_workload_the_render_lacks_fails():
    with pytest.raises(RenderError, match="names grafna, which"):
        targets("app", _deployment(PINNED), ("app", "grafna"))


def test_observability_scopes_its_prepull_to_grafana():
    """The named member: observability names Grafana, and code-server names nothing."""
    found, problems = role_defaults(["code-server", "observability"])
    assert problems == []
    assert found["observability"].prepull_workloads == ("grafana",)
    assert found["code-server"].prepull_workloads is None


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (
            "flux_prepull_timeout: 600s\nflux_prepull_workloads: grafana\n",
            "not a non-empty",
        ),
        ("flux_prepull_timeout: 600s\nflux_prepull_workloads: []\n", "not a non-empty"),
        ("flux_prepull_workloads: [grafana]\n", "no flux_prepull_timeout"),
    ],
)
def test_a_prepull_scope_that_cannot_apply_is_a_problem(tmp_path, text, problem):
    defaults = tmp_path / "app" / "defaults"
    defaults.mkdir(parents=True)
    (defaults / "main.yml").write_text(text)
    found, problems = role_defaults(["app"], tmp_path)
    assert found == {}
    [line] = problems
    assert problem in line


def test_only_the_backoff_row_refuses_a_prepull_job_set_to_zero():
    # The red test above accepts any row; this pins the one that holds the retry.
    files = prepull_files("app", [({"nodeSelector": {"h": "a"}}, ["app:1"])])
    configmap: dict = as_object(
        yaml_fast.safe_load(files["configmap.yaml"]), "configmap.yaml"
    )
    job: dict = as_object(yaml_fast.safe_load(files["job.yaml"]), "job.yaml")
    job["spec"]["backoffLimit"] = 0
    job["metadata"]["name"] = f"prepull-app-{job_spec_digest8(job)}"
    offences = problems({"app-prepull": [job, configmap]})
    assert {line.split(":", 1)[0] for line in offences} == {"backoff"}
