"""The crowdsec-jobs sidecar's `/jobs` directory, written the way the kubelet writes it.

The `crowdsec-jobs-code` volume mounts each key of `crowdsec-jobs` at its path. `write_jobs_dir`
follows the rendered volume, so an item the Deployment drops is missing here too.
"""

from pathlib import Path

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object, as_object_list


def jobs_configmaps() -> dict[str, dict[str, str]]:
    """Each ConfigMap the `jobs_configmap` builder function writes, by name, to its data."""
    docs: list[dict] = [
        as_object(doc, "jobs-configmap.yaml")
        for doc in yaml_fast.safe_load_all(
            render_role_template("crowdsec", "jobs-configmap.yaml")
        )
        if doc
    ]
    return {doc["metadata"]["name"]: doc["data"] for doc in docs}


def crowdsec_pod() -> dict:
    """The pod spec of the rendered crowdsec Deployment."""
    deployments: list[dict] = as_object_list(
        list(
            yaml_fast.safe_load_all(render_role_template("crowdsec", "deployment.yaml"))
        ),
        "crowdsec deployment.yaml",
    )
    [deployment] = deployments
    return deployment["spec"]["template"]["spec"]


def write_jobs_dir(root: Path) -> Path:
    """Write the sidecar's `/jobs` under `root` from the rendered volume and ConfigMaps."""
    [volume] = [
        v for v in crowdsec_pod()["volumes"] if v["name"] == "crowdsec-jobs-code"
    ]
    data = jobs_configmaps()[volume["configMap"]["name"]]
    for item in volume["configMap"]["items"]:
        path = root / item["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data[item["key"]])
    return root
