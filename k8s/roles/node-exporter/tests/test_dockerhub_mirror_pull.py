"""The DaemonSet points the dockerhub-mirror-pull sidecar at the exporter's own image, by digest.

It runs ghcr-mirror-pull.sh with CHECK, REPOSITORY and REFERENCE set. The `dockerhub` rows of
test_ghcr_mirror_pull.py run the script that way and hold its deadline to the alert rules.

Run: uv run pytest k8s/roles/node-exporter/tests/test_dockerhub_mirror_pull.py
"""

from _helpers import K8S_ROLES, load_defaults
from _k8s_render import rendered_k8s_text
from lib import yaml_fast
from lib.json_types import as_object

ROLE = K8S_ROLES / "node-exporter"
SCRIPT = ROLE / "files" / "ghcr-mirror-pull.sh"
CHECK = "dockerhub-mirror-pull"


def test_the_sidecar_gets_the_exporters_own_digest_through_zot_on_both_nodes():
    docs: list[dict] = [
        as_object(d, "daemonset.yaml")
        for d in yaml_fast.safe_load_all(
            rendered_k8s_text("node-exporter", "daemonset.yaml")
        )
        if d
    ]
    [ds] = docs
    pod = ds["spec"]["template"]["spec"]
    containers = {c["name"]: c for c in pod["containers"]}
    sidecar, exporter = containers[CHECK], containers["node-exporter"]
    assert sidecar["command"][-1].strip() == SCRIPT.read_text().strip()
    env = {e["name"]: e.get("value") for e in sidecar["env"]}
    image = load_defaults(ROLE)["node_exporter_k8s_image"]
    repository, digest = image.split("@")
    # A first component naming a registry would leave docker.io, and the GET would 404.
    assert "." not in repository.split("/")[0], image
    assert env["CHECK"] == CHECK
    assert env["REPOSITORY"] == repository.rsplit(":", 1)[0]
    assert env["REFERENCE"] == digest
    assert env["LOCAL_ENDPOINT"] == "http://localhost:5006", env
    assert env["REMOTE_ENDPOINT"].endswith(":5006"), env
    assert env["LOCAL_PREFIX"] == env["REMOTE_PREFIX"] == "dockerhub/", env
    [mount] = sidecar["volumeMounts"]
    assert env["TEXTFILE_DIR"] == mount["mountPath"]
    [read] = [m for m in exporter["volumeMounts"] if m["name"] == mount["name"]]
    assert f"--collector.textfile.directory={read['mountPath']}" in exporter["args"]
