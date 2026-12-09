"""slskd deletes finished searches after `slskd_k8s_search_retention_minutes`.

The key has no environment variable, so the role ships it in the `slskd-options` ConfigMap and
points `SLSKD_CONFIG` at the mounted file.
"""

from _helpers import K8S_ROLES
from lib import yaml_fast
from lib.json_types import as_object
from lib.guard_jinja_env import register_ansible_filters
from lib.k8s_roles import k8s_entries

from lib.k8s_yaml import install_lookup
from lib.render_context import render_context
from lib.render_guard import make_env
from lib.repo_paths import SHARED_TPL

ROLE = K8S_ROLES / "slskd"


def _render(template: str) -> dict:
    ctx = render_context(
        ROLE,
        overrides={"container_item": k8s_entries()["slskd"]},
        strict=True,
    )
    env = make_env([ROLE / "templates", SHARED_TPL])
    install_lookup(env, ctx)
    register_ansible_filters(env)
    [doc] = [
        as_object(d, template)
        for d in yaml_fast.safe_load_all(env.get_template(template).render(**ctx))
        if d
    ]
    return doc


def test_slskd_reads_the_search_retention_from_the_mounted_options_file():
    configmap = _render("configmap-options.yaml.j2")
    options: dict = as_object(
        yaml_fast.safe_load(configmap["data"]["slskd.yml"]), "slskd.yml"
    )
    assert options["retention"]["search"] >= 5  # slskd refuses to start below 5 minutes

    pod = _render("deployment.yaml.j2")["spec"]["template"]["spec"]
    [slskd] = [c for c in pod["containers"] if c["name"] == "slskd"]
    [config_path] = [e["value"] for e in slskd["env"] if e["name"] == "SLSKD_CONFIG"]
    [mount] = [m for m in slskd["volumeMounts"] if m["name"] == "slskd-options"]
    [volume] = [v for v in pod["volumes"] if v["name"] == "slskd-options"]
    assert config_path == f"{mount['mountPath']}/slskd.yml"
    assert volume["configMap"]["name"] == configmap["metadata"]["name"]


def test_upload_limits_sit_under_transfers_where_slskd_026_reads_them():
    configmap = _render("configmap-options.yaml.j2")
    options: dict = as_object(
        yaml_fast.safe_load(configmap["data"]["slskd.yml"]), "slskd.yml"
    )
    # slskd 0.26 exits "Invalid configuration" on a top-level `global` or `groups` key.
    assert not {"global", "groups"} & options.keys()
    assert options["transfers"]["upload"]["slots"] >= 1
