"""Each builder shape writes what the shared template it mirrors writes.

A shape lives twice while some roles render templates and others builders: under
`k8s/templates/` and in `renderer.builders`. A fix to one alone would give the two kinds of
role different manifests, so each test here renders the template and compares the builder's
value with it, key order included. Matching order keeps a role's move to a builder from
changing a rendered byte.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_shapes_match_templates.py
"""

import functools
import json
from pathlib import Path
from typing import Any

import pytest

from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import (
    CLAIM_TEMPLATE,
    SECRET_TEMPLATE,
    SHARED_MANIFEST_DEFAULTS,
    k8s_entries,
    shared_default_templates,
)
from lib.repo_paths import K8S_ROLES
from lib.tag_kinds import VERIFY
from renderer.builders import crowdsec, edge, job, route_copies, servarr, workload
from renderer.builders import role as builder_role
from renderer.builders.payload import role_file
from renderer.renderer_lib.cluster import (
    FLUX_JOB_CONNECT,
    flux_job_image,
    render_tag,
    role_context,
)
from renderer.renderer_lib.environment import loader_name, render_file, renderer_env
from renderer.shadow_diff import stub_vars

SERVICE = SHARED_MANIFEST_DEFAULTS["service.yaml"]
ROUTE = SHARED_MANIFEST_DEFAULTS["ingressroute.yaml"]
HOST_BACKED = {"deploy-ui", "tft-dev"}


def _takers(template: str) -> list[str]:
    """Each role the renderer renders the shared `template` for."""
    return sorted(
        role
        for role in k8s_entries()
        if (K8S_ROLES / role).is_dir()
        and any(p.name == template for p in shared_default_templates(role))
    )


@functools.cache
def _context(role: str, **overrides: object) -> dict:
    return role_context(role, {**stub_vars(), **overrides})[0]


def _template(ctx: dict, template: str) -> list:
    env = renderer_env(Path(ctx["role_path"]) / "templates", ctx)
    return [d for d in yaml_fast.safe_load_all(render_file(env, template, ctx)) if d]


def _same(built: object, rendered: object) -> bool:
    return json.dumps(built) == json.dumps(rendered)


@pytest.mark.parametrize("role", sorted(set(_takers(SERVICE)) - HOST_BACKED))
def test_the_default_service_matches_its_template(role):
    ctx = _context(role)
    assert _same([edge.default_service(ctx)], _template(ctx, SERVICE))


@pytest.mark.parametrize("role", sorted(HOST_BACKED))
def test_a_host_backed_entry_takes_the_host_service_and_not_the_default(role):
    ctx = _context(role)
    service, endpoints = edge.host_service(ctx)
    assert "selector" not in service["spec"]
    assert endpoints["endpoints"][0]["addresses"] == [ctx["k8s_node_client_ip"]]
    with pytest.raises(ValueError, match="host_backed"):
        edge.default_service(ctx)


def _bypasses(role: str) -> bool:
    """Whether the role's entry adds public bypass routes, which the default template never writes."""
    return "bridge_bypass_prefixes" in k8s_entries()[role]


@pytest.mark.parametrize(
    "role", [role for role in _takers(ROUTE) if not _bypasses(role)]
)
def test_the_default_routes_match_their_template(role):
    ctx = _context(role)
    assert _same(edge.default_ingressroutes(ctx), _template(ctx, ROUTE))


@pytest.mark.parametrize(
    "overrides",
    [{"k8s_public_route": False}, {"k8s_tls_cert_resolver": ""}],
    ids=["no-public-route", "no-cert-resolver"],
)
def test_the_default_routes_match_their_template_at_each_cluster_setting(overrides):
    ctx = _context("karma", **overrides)
    assert _same(edge.default_ingressroutes(ctx), _template(ctx, ROUTE))


_BYPASS_ROUTES = """\
{% from 'ingressroute.yml.j2' import ingressroute with context %}
---
{{ ingressroute(container_item.name, container_item.hostname, container_item.port, extra_middlewares=['csp-karakeep'], bypass_prefixes=container_item.bridge_bypass_prefixes, public_middlewares=['edge-only']) }}
"""


@pytest.mark.parametrize(
    "overrides",
    [{}, {"k8s_public_route": False}, {"k8s_tls_cert_resolver": ""}],
    ids=["public", "no-public-route", "no-cert-resolver"],
)
def test_the_routes_of_an_entry_with_bypass_prefixes_match_the_macro(
    tmp_path, overrides
):
    ctx = _context("karakeep", **overrides)
    (tmp_path / "routes.yaml.j2").write_text(_BYPASS_ROUTES)
    rendered = [
        d
        for d in yaml_fast.safe_load_all(
            render_file(renderer_env(tmp_path, ctx), "routes.yaml.j2", ctx)
        )
        if d
    ]

    built = edge.default_ingressroutes(
        ctx, extra_middlewares=["csp-karakeep"], public_middlewares=["edge-only"]
    )

    assert _same(built, rendered)
    names = [route["metadata"]["name"] for route in built]
    assert ("karakeep-public-api-v1" in names) == ctx["k8s_public_route"]
    edge_only = {
        route["metadata"]["name"]
        for route in built
        for rule in route["spec"]["routes"]
        if {"name": "edge-only"} in rule["middlewares"]
    }
    assert edge_only == ({"karakeep-public"} if ctx["k8s_public_route"] else set())


def test_a_route_takes_its_own_rate_limit_and_the_cluster_ip():
    ctx = _context("tft-assistant")

    built = edge.default_ingressroutes(ctx, rate_limit="burst", native_lb=True)

    rules = [route["spec"]["routes"][0] for route in built]
    assert [rule["middlewares"] for rule in rules] == [
        [{"name": "burst"}, {"name": "authelia"}],
        [{"name": "burst-proxied"}, {"name": "authelia"}],
    ]
    assert [rule["services"] for rule in rules] == [
        [{"name": "tft-assistant", "port": 8080, "nativeLB": True}]
    ] * 2


def test_the_roles_compared_hold_their_named_members():
    """Non-vacuity: a derived list that came back empty would compare nothing and pass."""
    services, routes = _takers(SERVICE), _takers(ROUTE)
    assert HOST_BACKED | {"karma", "home-assistant"} <= set(services)
    assert {"karma", "jellyfin"} <= set(routes)
    assert _bypasses("karakeep") and not _bypasses("karma")


_SHELLS = """\
{% from 'workload-shell.yml.j2' import spec_shell, pod_shell with context %}
{% from 'security-context.yml.j2' import hardened_security_context with context %}
{% from 'container-resources.yml.j2' import container_resources with context %}
{% from 'pod-affinity.yml.j2' import node_affinity_preference with context %}
{% from 'lsio-env.yml.j2' import lsio_env with context %}
spec:
{{ spec_shell('Recreate') }}
  template:
    spec:
{{ pod_shell('homelab-standard', run_as_user=1000, run_as_group=1001, fs_group=1002) }}
{{ node_affinity_preference('daniel-server') }}
      containers:
        - name: with-everything
{{ hardened_security_context(non_root=true) }}
{{ container_resources(cpu_limit='500m', mem_limit='256Mi', cpu_request=1, mem_request='64Mi') }}
        - name: with-nothing
{{ hardened_security_context() }}
        - name: with-capabilities
{{ hardened_security_context(writable_root="not tried read-only", run_as_user=1000, run_as_group=1001, add=['CHOWN', 'SETUID']) }}
          env:
{{ lsio_env() }}
bare:
  template:
    spec:
{{ pod_shell('homelab-critical') }}
account:
  template:
    spec:
{{ pod_shell('homelab-standard', service_account='reader', automount=true, run_as_user=1000, non_root=true) }}
unmounted:
  template:
    spec:
{{ pod_shell('homelab-standard', service_account='reader') }}
"""


def test_the_workload_shapes_match_their_macros(tmp_path):
    ctx = _context("karma")
    (tmp_path / "shells.yaml.j2").write_text(_SHELLS)
    doc: dict = as_object(
        yaml_fast.safe_load(
            render_file(renderer_env(tmp_path, ctx), "shells.yaml.j2", ctx)
        ),
        "shells.yaml.j2",
    )
    pod = doc["spec"]["template"]["spec"]
    everything, nothing, capabilities = pod.pop("containers")
    affinity = {"affinity": pod.pop("affinity")}
    spec = {k: v for k, v in doc["spec"].items() if k != "template"}

    assert _same(workload.spec_shell("Recreate"), spec)
    assert _same(
        workload.pod_shell(
            "homelab-standard", run_as_user=1000, run_as_group=1001, fs_group=1002
        ),
        pod,
    )
    assert _same(
        workload.pod_shell("homelab-critical"), doc["bare"]["template"]["spec"]
    )
    assert _same(
        workload.pod_shell(
            "homelab-standard",
            service_account="reader",
            automount=True,
            run_as_user=1000,
            non_root=True,
        ),
        doc["account"]["template"]["spec"],
    )
    assert _same(
        workload.pod_shell("homelab-standard", service_account="reader"),
        doc["unmounted"]["template"]["spec"],
    )
    assert _same(workload.node_affinity_preference("daniel-server"), affinity)
    assert _same(
        workload.hardened_security_context(non_root=True),
        everything["securityContext"],
    )
    assert _same(workload.hardened_security_context(), nothing["securityContext"])
    assert _same(
        workload.hardened_security_context(
            writable_root="not tried read-only",
            run_as_user=1000,
            run_as_group=1001,
            add=["CHOWN", "SETUID"],
        ),
        capabilities["securityContext"],
    )
    assert _same(workload.lsio_env(ctx), capabilities["env"])
    assert _same(
        workload.container_resources(
            cpu_limit="500m", mem_limit="256Mi", cpu_request=1, mem_request="64Mi"
        ),
        everything["resources"],
    )


_EDGES = """\
{% from 'service.yml.j2' import service with context %}
{% from 'networkpolicy.yml.j2' import networkpolicy with context %}
{% from 'ingressroute.yml.j2' import ingressroute, monitoring_route with context %}
---
{{ service('exporter', 9100, port_name='metrics') }}
---
{{ service('plain', 80) }}
---
{{ service('apart', 80, port_name='http', namespace='elsewhere') }}
---
{{ networkpolicy('exporter', 9100, ['prometheus', 'homepage']) }}
---
{{ monitoring_route(container_item.name, container_item.hostname, container_item.port, '/api/', extra_client_cidrs=['10.42.0.0/16']) }}
---
{{ monitoring_route(container_item.name, container_item.hostname, container_item.port, '/health') }}
---
{{ monitoring_route(container_item.name ~ '-push', container_item.hostname, container_item.port, '/push', extra_client_cidrs=['10.0.0.9/32'], service_name=container_item.name) }}
---
{{ ingressroute('upstream', 'door', 80, namespace='elsewhere', public=false) }}
---
{{ ingressroute('upstream', 'door', 80, namespace='elsewhere') }}
"""


@pytest.mark.parametrize(
    "overrides", [{}, {"k8s_tls_cert_resolver": ""}], ids=["resolver", "no-resolver"]
)
def test_the_edge_shapes_match_their_macros(tmp_path, overrides):
    ctx = _context("karma", **overrides)
    (tmp_path / "edges.yaml.j2").write_text(_EDGES)
    rendered = [
        d
        for d in yaml_fast.safe_load_all(
            render_file(renderer_env(tmp_path, ctx), "edges.yaml.j2", ctx)
        )
        if d
    ]

    assert _same(
        [
            edge.service(ctx, "exporter", 9100, port_name="metrics"),
            edge.service(ctx, "plain", 80),
            edge.service(ctx, "apart", 80, port_name="http", namespace="elsewhere"),
            edge.networkpolicy(ctx, "exporter", 9100, ["prometheus", "homepage"]),
            edge.monitoring_route(ctx, "/api/", extra_client_cidrs=["10.42.0.0/16"]),
            edge.monitoring_route(ctx, "/health"),
            edge.monitoring_route(ctx, "/push", ["10.0.0.9/32"], door="-push"),
            *edge.ingressroutes(ctx, "upstream", "door", 80, "elsewhere", public=False),
            *edge.ingressroutes(
                ctx, "upstream", "door", 80, "elsewhere", public=ctx["k8s_public_route"]
            ),
        ],
        rendered,
    )


_ORIGIN_PULL = """\
{% from 'origin-pull.yml.j2' import origin_pull_ca_secret, origin_pull_tlsoption with context %}
---
{{ origin_pull_tlsoption('elsewhere') }}
---
{{ origin_pull_ca_secret('elsewhere') }}
"""


def test_the_origin_pull_copies_match_their_macros(tmp_path):
    ctx = _context("karma")
    (tmp_path / "origin-pull.yaml.j2").write_text(_ORIGIN_PULL)
    rendered = [
        d
        for d in yaml_fast.safe_load_all(
            render_file(renderer_env(tmp_path, ctx), "origin-pull.yaml.j2", ctx)
        )
        if d
    ]

    copies = route_copies.route_copies(ctx, "elsewhere", public=True)
    assert [copy["metadata"]["name"] for copy in copies[-2:]] == [
        "modern",
        "cloudflare-origin-pull",
    ]
    assert _same(
        [copies[-1], route_copies.origin_pull_ca_secret(ctx, "elsewhere")], rendered
    )


_PINNED = """\
{% from 'pod-affinity.yml.j2' import node_affinity_required with context %}
spec:
  template:
    spec:
{{ node_affinity_required('daniel-box') }}
"""


def test_the_required_node_pin_matches_its_macro(tmp_path):
    (tmp_path / "pinned.yaml.j2").write_text(_PINNED)
    doc: dict = as_object(
        yaml_fast.safe_load(
            render_file(renderer_env(tmp_path, {}), "pinned.yaml.j2", {})
        ),
        "pinned.yaml.j2",
    )

    assert _same(
        workload.node_affinity_required("daniel-box"), doc["spec"]["template"]["spec"]
    )


@pytest.mark.parametrize(
    ("arguments", "refusal"),
    [
        ({"writable_root": "untried"}, "two or more words"),
        ({"run_as_user": 0}, "a root container"),
    ],
    ids=["a one-word reason", "root"],
)
def test_a_security_context_the_macro_refuses_is_flagged(arguments, refusal):
    with pytest.raises(ValueError, match=refusal):
        workload.hardened_security_context(**arguments)


def _scratch(tmp_path: Path, source: str, ctx: dict) -> list:
    """The documents of `source`, rendered as a template beside the shared ones."""
    (tmp_path / "scratch.yaml.j2").write_text(source)
    text = render_file(renderer_env(tmp_path, ctx), "scratch.yaml.j2", ctx)
    return [d for d in yaml_fast.safe_load_all(text) if d]


_AGENT = """\
{% from 'crowdsec-agent.yml.j2' import crowdsec_agent_init_containers, crowdsec_agent_sidecar, crowdsec_agent_volumes with context %}
initContainers:
{{ crowdsec_agent_init_containers('authelia', log_volume='app-logs', log_dir='/var/log/app', log_file='app.log', uid=1000, gid=1001) }}
containers:
{{ crowdsec_agent_sidecar('authelia', collections='owner/app', log_volume='app-logs', log_dir='/var/log/app', cpu_limit='0.5', mem_limit='256Mi', cpu_request='50m', mem_request='64Mi') }}
volumes:
{{ crowdsec_agent_volumes('authelia') }}
"""


def test_the_crowdsec_agent_shapes_match_their_macros(tmp_path):
    ctx = _context("authelia")
    log = crowdsec.AgentLog("app-logs", "/var/log/app", "app.log")
    (pod,) = _scratch(tmp_path, _AGENT, ctx)
    resources = workload.container_resources(
        cpu_limit="0.5", mem_limit="256Mi", cpu_request="50m", mem_request="64Mi"
    )

    assert _same(crowdsec.init_containers(ctx, log, 1000, 1001), pod["initContainers"])
    assert _same(
        [crowdsec.sidecar(ctx, "authelia", log, "owner/app", resources)],
        pod["containers"],
    )
    assert _same(crowdsec.volumes("authelia"), pod["volumes"])


def _inline(tmp_path: Path, ctx: dict, text: str) -> list:
    """The documents of `text`, a template that calls shared macros, rendered with `ctx`."""
    (tmp_path / "inline.yaml.j2").write_text(text)
    env = renderer_env(tmp_path, ctx)
    return [
        d for d in yaml_fast.safe_load_all(render_file(env, "inline.yaml.j2", ctx)) if d
    ]


def _same_objects(built: object, rendered: object) -> bool:
    return json.dumps(built, sort_keys=True) == json.dumps(rendered, sort_keys=True)


_SCOPED_MONITORING = """\
{% from 'ingressroute.yml.j2' import monitoring_route with context %}
{{ monitoring_route(container_item.name, container_item.hostname, container_item.port,
                    '/api/v3/queue', extra_client_cidrs=['10.42.0.1/32', '10.42.1.1/32'],
                    include_bridge_ip=false) }}
"""


def test_a_monitoring_route_without_the_bridge_address_matches_its_macro(tmp_path):
    ctx = _context("radarr")
    built = edge.monitoring_route(
        ctx,
        "/api/v3/queue",
        ["10.42.0.1/32", "10.42.1.1/32"],
        include_bridge_ip=False,
    )
    assert _same([built], _inline(tmp_path, ctx, _SCOPED_MONITORING))


def test_a_monitoring_route_with_no_client_is_flagged():
    with pytest.raises(ValueError, match="at least one client CIDR"):
        edge.monitoring_route(
            _context("radarr"), "/api/v3/queue", include_bridge_ip=False
        )


_ARR = """\
{% from 'arr-deployment.yml.j2' import arr_deployment with context %}
{{ arr_deployment('radarr', image='app:1', port=container_item.port, rollout_timeout='660s',
                  log_level='info', log_rotate='10', docker_mods='mods',
                  config_claim='radarr-config', media_claim='media-data',
                  exportarr_image='exportarr:1', cpu_limit='1', mem_limit='1Gi',
                  cpu_request='100m', mem_request='128Mi'EXTRA) }}
"""
_ARR_ARGS: dict[str, Any] = {
    "image": "app:1",
    "exportarr_image": "exportarr:1",
    "rollout_timeout": "660s",
    "log_level": "info",
    "log_rotate": "10",
    "docker_mods": "mods",
    "config_claim": "radarr-config",
    "media_claim": "media-data",
    "cpu_limit": "1",
    "mem_limit": "1Gi",
    "cpu_request": "100m",
    "mem_request": "128Mi",
}


@pytest.mark.parametrize(
    ("template_extra", "extra"),
    [
        ("", {}),
        (
            ", additional_metrics=true, allowed_hosts_extra=['10.43.0.9']",
            {"additional_metrics": True, "allowed_hosts_extra": ["10.43.0.9"]},
        ),
    ],
    ids=["plain", "metrics-and-allowed-hosts"],
)
def test_the_arr_deployment_matches_its_macro(tmp_path, template_extra, extra):
    ctx = _context("radarr")
    built = servarr.deployment(ctx, "radarr", **_ARR_ARGS, **extra)
    rendered = _inline(tmp_path, ctx, _ARR.replace("EXTRA", template_extra))
    assert _same_objects([built], rendered)


_JOBS = """\
{% from 'digest-job.yml.j2' import digest_job, verify_sa with context %}
{% set head %}
backoffLimit: 1
activeDeadlineSeconds: 300
{% endset %}
{% set env %}
- name: URL
  value: http://widget
{% endset %}
{{ digest_job(name='widget-verify', script='check.py', script_text='print(1)\\n', head=head,
              env=env, verify_legs=true) }}
{{ digest_job(name='widget-seed', script='seed.py', script_text='print(2)\\n', head=head,
              env=env, sa='widget-verify', container='seed',
              annotations='homelab/job-kind: mutation') }}
{{ verify_sa('widget-verify') }}
"""


def test_the_digest_job_matches_its_macro(tmp_path):
    ctx = {
        "k8s_namespace": "homelab",
        "flux_job_image": "python:3",
        "flux_job_connect": "# connect\n",
        "flux_job_verify": "# verify\n",
    }
    head = {"backoffLimit": 1, "activeDeadlineSeconds": 300}
    env = [{"name": "URL", "value": "http://widget"}]
    built = [
        *job.digest_job(
            ctx, "widget-verify", "check.py", "print(1)\n", head, env, verify_legs=True
        ),
        *job.digest_job(
            ctx,
            "widget-seed",
            "seed.py",
            "print(2)\n",
            head,
            env,
            sa="widget-verify",
            container="seed",
            annotations={"homelab/job-kind": "mutation"},
        ),
        job.verify_sa(ctx, "widget-verify"),
    ]
    assert _same(built, _inline(tmp_path, ctx, _JOBS))


def test_the_notification_seed_matches_its_template():
    stubs = stub_vars()
    text = render_tag("radarr", stubs).kinds[VERIFY]["notification.yaml"]
    rendered: list[Any] = [d for d in yaml_fast.safe_load_all(text) if d]
    env = rendered[-1]["spec"]["template"]["spec"]["containers"][0]["env"]
    (digest,) = [e["value"] for e in env if e["name"] == "ARR_DEPLOYMENT_DIGEST8"]
    ctx = {
        **_context("radarr"),
        "flux_job_image": flux_job_image(),
        "flux_job_connect": FLUX_JOB_CONNECT.read_text(),
    }
    built = servarr.notification_seed(
        ctx,
        role_file(ctx, "defaults/main.yml", role="arr-notification"),
        role_file(ctx, "files/seed_arr_notification.py", role="arr-notification"),
        digest,
    )
    assert _same(built, rendered)


def _declaring(key: str) -> list[str]:
    """Each role whose defaults set the top-level `key`."""
    return sorted(
        path.parents[1].name
        for path in K8S_ROLES.glob("*/defaults/main.yml")
        if f"\n{key}:" in path.read_text()
    )


def _default_file(ctx: dict, template: Path, **loop_vars: object) -> list:
    env = renderer_env(Path(ctx["role_path"]) / "templates", ctx)
    text = render_file(env, loader_name(env, template), {**ctx, **loop_vars})
    return [d for d in yaml_fast.safe_load_all(text) if d]


@pytest.mark.parametrize("role", _declaring("k8s_claims"))
def test_the_claim_matches_its_template(role):
    ctx = _context(role)
    for claim in ctx["k8s_claims"]:
        built = builder_role.claim(ctx, claim)
        assert _same([built], _default_file(ctx, CLAIM_TEMPLATE, manifests_claim=claim))


@pytest.mark.parametrize("role", _declaring("render_secrets"))
def test_the_declared_secret_matches_its_template(role):
    ctx = _context(role)
    for entry in ctx["render_secrets"]:
        built = builder_role.declared_secret(ctx, entry)
        assert _same(
            [built], _default_file(ctx, SECRET_TEMPLATE, manifests_secret=entry)
        )


KNOWN_CLAIM_ROLES = {"sonarr", "media-volume", "observability"}
KNOWN_SECRET_ROLES = {"sonarr"}


def test_the_default_file_roles_hold_their_named_members():
    """Non-vacuity: a role list that came back empty would compare nothing and pass."""
    assert KNOWN_CLAIM_ROLES <= set(_declaring("k8s_claims"))
    assert KNOWN_SECRET_ROLES <= set(_declaring("render_secrets"))
