"""traefik and authelia build their CrowdSec agent from one library module, driven by one map.

`scripts/renderer/builders/crowdsec.py` carries the three seeding init containers, the
`crowdsec-agent` sidecar and the volumes they share.

`crowdsec_k8s_sidecar_agents` in group_vars maps each host app to the LAPI machine its agent
logs in as. Four readers derive from it, in roles that cannot see each other's defaults: the
sidecar's AGENT_USERNAME, the crowdsec LAPI pod's `lapi-register` initContainer, observability's
`crowdsec-<app>-agent` scrape jobs and netpol-baseline's :6060 grant, which
`test_crowdsec_sidecars_are_scraped.py` covers. A machine one reader names and another does not is an agent
that cannot log in, or one nothing scrapes.

The caller guard is textual, because a call and a written-out copy render the same manifest,
so only the builder's source tells them apart. The map's readers are checked on the render.

Run: uv run pytest tests/k8s/workloads/test_crowdsec_agent_sidecar_shares_one_macro.py
"""

import re

from _helpers import K8S_ROLES
from lib.repo_paths import builder_files
from _k8s_render import host_context, rendered_role_docs, rendered_docs
from lib import yaml_fast
from lib.json_types import as_object

CALLERS = ("authelia", "traefik")

# The three shapes of `scripts/renderer/builders/crowdsec.py`, and a copy of what they write.
_SHAPES = ("init_containers", "sidecar", "volumes")
_COPIED_IN_BUILDER = re.compile(
    r'"name": "(crowdsec-(?:agent|hub-install|config-install|data-install|etc|data|'
    r'agent-tmp|secret))"'
)


def _agents() -> dict[str, str]:
    return host_context()["crowdsec_k8s_sidecar_agents"]


def builder_offences(text: str) -> list[str]:
    """One line per way this builder is not just calling the library's three shapes."""
    offences = [
        f"no crowdsec.{name}() call"
        for name in _SHAPES
        if f"crowdsec.{name}(" not in text
    ]
    offences += [
        f"`{name}` written out instead of the shape"
        for name in _COPIED_IN_BUILDER.findall(text)
    ]
    return offences


def test_a_builder_that_writes_a_copy_is_flagged():
    copy = 'sidecar = {"name": "crowdsec-agent", "image": ctx["crowdsec_k8s_image"]}\n'
    offences = builder_offences(copy)
    assert "no crowdsec.sidecar() call" in offences
    assert "`crowdsec-agent` written out instead of the shape" in offences


def test_a_builder_that_calls_the_shapes_is_clean():
    text = (
        "init = crowdsec.init_containers(ctx, LOG, uid, gid)\n"
        'containers.append(crowdsec.sidecar(ctx, "x", LOG, collections, resources))\n'
        'volumes = [{"name": "crowdsec-key"}, *crowdsec.volumes("x")]\n'
    )
    assert builder_offences(text) == []


def test_each_caller_calls_the_shapes_and_copies_nothing():
    for role in CALLERS:
        source = "".join(path.read_text() for path in builder_files(K8S_ROLES / role))
        assert builder_offences(source) == [], role


def test_the_agent_map_names_exactly_the_callers():
    assert set(_agents()) == set(CALLERS)


def test_each_sidecar_logs_in_as_its_mapped_machine():
    usernames = {}
    for role, _template, doc in rendered_docs():
        if role not in CALLERS or doc.get("kind") != "Deployment":
            continue
        for container in doc["spec"]["template"]["spec"]["containers"]:
            if container["name"] == "crowdsec-agent":
                env = {e["name"]: e.get("value") for e in container["env"]}
                usernames[role] = env["AGENT_USERNAME"]
    assert usernames == _agents()


def test_the_lapi_register_init_registers_every_mapped_machine():
    [script] = [
        init["command"][-1]
        for _role, _template, doc in rendered_role_docs("crowdsec")
        if doc.get("kind") == "Deployment"
        for init in doc["spec"]["template"]["spec"]["initContainers"]
        if init["name"] == "lapi-register"
    ]
    [machines] = re.findall(r"^for machine in (.+); do$", script, re.MULTILINE)
    assert set(_agents().values()) <= set(machines.split())


def test_each_mapped_app_has_a_scrape_job():
    jobs = None
    for _role, template, doc in rendered_role_docs("observability"):
        if template == "prometheus.yaml" and doc.get("kind") == "ConfigMap":
            prometheus: dict = as_object(
                yaml_fast.safe_load(doc["data"]["prometheus.yml"]), "prometheus.yml"
            )
            jobs = prometheus["scrape_configs"]
    assert jobs, "no prometheus ConfigMap rendered"
    names = {j["job_name"] for j in jobs if j["job_name"].endswith("-agent")}
    assert names == {f"crowdsec-{app}-agent" for app in _agents()}
