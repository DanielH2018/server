"""Lidarr's weekly zip lives on its own backed-up claim, mounted over its backup folder.

Lidarr's daily Housekeeping VACUUMs lidarr.db, so `lidarr-config` would re-upload the whole
database to B2 every week. That claim is off backup, and `lidarr-backups`, mounted at
`/config/Backups`, is the claim B2 stores.
"""

from _k8s_render import pod_spec, render_role_template
from lib import yaml_fast
from lib.json_types import as_object


def test_lidarr_writes_its_backup_zips_to_the_backups_claim():
    rendered = render_role_template("lidarr", "deployment.yaml.j2")
    docs = [
        as_object(d, "lidarr deployment.yaml")
        for d in yaml_fast.safe_load_all(rendered)
        if d
    ]
    [deployment] = [d for d in docs if d.get("kind") == "Deployment"]
    pod = pod_spec(deployment)
    [app] = [c for c in pod["containers"] if c["name"] == "lidarr"]
    [mount] = [m for m in app["volumeMounts"] if m["mountPath"] == "/config/Backups"]
    claims = {
        v["name"]: v["persistentVolumeClaim"]["claimName"]
        for v in pod["volumes"]
        if "persistentVolumeClaim" in v
    }
    assert claims[mount["name"]] == "lidarr-backups"
    assert "subPath" not in mount
