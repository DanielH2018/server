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

import pytest

from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import (
    SHARED_MANIFEST_DEFAULTS,
    k8s_entries,
    shared_default_templates,
)
from lib.repo_paths import K8S_ROLES
from renderer.builders import edge, workload
from renderer.renderer_lib.cluster import role_context
from renderer.renderer_lib.environment import render_file, renderer_env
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
def test_a_host_backed_entry_has_no_default_service_shape(role):
    with pytest.raises(ValueError, match="host_backed"):
        edge.default_service(_context(role))


@pytest.mark.parametrize("role", _takers(ROUTE))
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


def test_the_roles_compared_hold_their_named_members():
    """Non-vacuity: a derived list that came back empty would compare nothing and pass."""
    services, routes = _takers(SERVICE), _takers(ROUTE)
    assert HOST_BACKED | {"karma", "home-assistant"} <= set(services)
    assert {"karma", "jellyfin"} <= set(routes)


_SHELLS = """\
{% from 'workload-shell.yml.j2' import spec_shell, pod_shell with context %}
{% from 'security-context.yml.j2' import hardened_security_context with context %}
{% from 'container-resources.yml.j2' import container_resources with context %}
spec:
{{ spec_shell('Recreate') }}
  template:
    spec:
{{ pod_shell('homelab-standard', run_as_user=1000, run_as_group=1001, fs_group=1002) }}
      containers:
        - name: with-everything
{{ hardened_security_context(non_root=true) }}
{{ container_resources(cpu_limit='500m', mem_limit='256Mi', cpu_request=1, mem_request='64Mi') }}
        - name: with-nothing
{{ hardened_security_context() }}
bare:
  template:
    spec:
{{ pod_shell('homelab-critical') }}
"""


def test_the_workload_shapes_match_their_macros(tmp_path):
    (tmp_path / "shells.yaml.j2").write_text(_SHELLS)
    doc: dict = as_object(
        yaml_fast.safe_load(
            render_file(renderer_env(tmp_path, {}), "shells.yaml.j2", {})
        ),
        "shells.yaml.j2",
    )
    pod = doc["spec"]["template"]["spec"]
    everything, nothing = pod.pop("containers")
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
        workload.hardened_security_context(non_root=True),
        everything["securityContext"],
    )
    assert _same(workload.hardened_security_context(), nothing["securityContext"])
    assert _same(
        workload.container_resources(
            cpu_limit="500m", mem_limit="256Mi", cpu_request=1, mem_request="64Mi"
        ),
        everything["resources"],
    )
