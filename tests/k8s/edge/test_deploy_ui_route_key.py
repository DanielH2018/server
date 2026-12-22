"""The deploy page's route sets the key deploy-ui.service checks on each write.

The route names a middleware in traefik's file-provider Secret, and the daemon reads the header
by name, so three files must agree.
"""

from deploy_ui_lib import deploy_ui_writes as writes
from lib import yaml_fast
from lib.json_types import as_object

from _k8s_render import render_role_template

_KEY = "route-key-value"


def _file_middlewares() -> dict:
    secret: dict = as_object(
        yaml_fast.safe_load(
            render_role_template(
                "traefik", "livesync-gate-secret.yaml", {writes.PROXY_KEY: _KEY}
            )
        ),
        "livesync-gate-secret.yaml",
    )
    config: dict = as_object(
        yaml_fast.safe_load(secret["stringData"]["livesync-gate.yml"]),
        "livesync-gate.yml",
    )
    return config["http"]["middlewares"]


def test_every_deploy_page_route_sets_the_daemons_key_after_authelia():
    docs: list[dict] = [
        as_object(doc, "ingressroute.yaml")
        for doc in yaml_fast.safe_load_all(
            render_role_template("deploy-ui", "ingressroute.yaml")
        )
    ]
    routes = [route for doc in docs for route in doc["spec"]["routes"]]
    assert routes
    for route in routes:
        names = [m["name"] for m in route["middlewares"]]
        assert names.index("authelia") < names.index("deploy-ui-key@file")
    headers = _file_middlewares()["deploy-ui-key"]["headers"]["customRequestHeaders"]
    assert headers == {writes.KEY_HEADER: _KEY}
