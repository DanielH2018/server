"""slskd deletes finished searches and old downloads after the role's retention settings.

The keys have no environment variable, so the role ships them in the `slskd-options` ConfigMap
and points `SLSKD_CONFIG` at the mounted file.
"""

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object


def _render(template: str) -> dict:
    [doc] = [
        as_object(d, template)
        for d in yaml_fast.safe_load_all(render_role_template("slskd", template))
        if d
    ]
    return doc


def test_slskd_reads_the_search_retention_from_the_mounted_options_file():
    configmap = _render("configmap-options.yaml")
    options: dict = as_object(
        yaml_fast.safe_load(configmap["data"]["slskd.yml"]), "slskd.yml"
    )
    assert options["retention"]["search"] >= 5  # slskd refuses to start below 5 minutes

    pod = _render("deployment.yaml")["spec"]["template"]["spec"]
    [slskd] = [c for c in pod["containers"] if c["name"] == "slskd"]
    [config_path] = [e["value"] for e in slskd["env"] if e["name"] == "SLSKD_CONFIG"]
    [mount] = [m for m in slskd["volumeMounts"] if m["name"] == "slskd-options"]
    [volume] = [v for v in pod["volumes"] if v["name"] == "slskd-options"]
    assert config_path == f"{mount['mountPath']}/slskd.yml"
    assert volume["configMap"]["name"] == configmap["metadata"]["name"]


def test_slskd_deletes_a_download_only_after_30_days():
    configmap = _render("configmap-options.yaml")
    options: dict = as_object(
        yaml_fast.safe_load(configmap["data"]["slskd.yml"]), "slskd.yml"
    )
    assert options["retention"]["files"] == {"complete": 30 * 24 * 60}


def test_upload_limits_sit_under_transfers_where_slskd_026_reads_them():
    configmap = _render("configmap-options.yaml")
    options: dict = as_object(
        yaml_fast.safe_load(configmap["data"]["slskd.yml"]), "slskd.yml"
    )
    # slskd 0.26 exits "Invalid configuration" on a top-level `global` or `groups` key.
    assert not {"global", "groups"} & options.keys()
    assert options["transfers"]["upload"]["slots"] >= 1
