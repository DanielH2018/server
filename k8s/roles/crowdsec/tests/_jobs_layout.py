"""The crowdsec-jobs sidecar's `/jobs` directory, written the way the kubelet writes it.

The `crowdsec-jobs-code` volume projects two ConfigMaps: every key of `crowdsec-jobs` flat,
and the items of `crowdsec-jobs-lib` at their nested paths. `write_jobs_dir` follows the
rendered volume, so a source or an item the Deployment drops is missing here too.
"""

from pathlib import Path

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object, as_object_list


def jobs_configmaps() -> dict[str, dict[str, str]]:
    """Each ConfigMap `jobs-configmap.yaml.j2` renders, by name, to its data."""
    docs: list[dict] = [
        as_object(doc, "jobs-configmap.yaml")
        for doc in yaml_fast.safe_load_all(
            render_role_template("crowdsec", "jobs-configmap.yaml.j2")
        )
        if doc
    ]
    return {doc["metadata"]["name"]: doc["data"] for doc in docs}


def write_jobs_dir(root: Path) -> Path:
    """Write the sidecar's `/jobs` under `root` from the rendered volume and ConfigMaps."""
    deployments: list[dict] = as_object_list(
        list(
            yaml_fast.safe_load_all(
                render_role_template("crowdsec", "deployment.yaml.j2")
            )
        ),
        "crowdsec deployment.yaml",
    )
    [deployment] = deployments
    [volume] = [
        v
        for v in deployment["spec"]["template"]["spec"]["volumes"]
        if v["name"] == "crowdsec-jobs-code"
    ]
    configmaps = jobs_configmaps()
    for source in volume["projected"]["sources"]:
        data = configmaps[source["configMap"]["name"]]
        items = source["configMap"].get("items") or [
            {"key": key, "path": key} for key in data
        ]
        for item in items:
            path = root / item["path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data[item["key"]])
    return root
