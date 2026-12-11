"""The shapes of a role with sidecars and Jobs write what their shared templates write.

`test_builder_shapes_match_templates.py` holds the workload and edge shapes. This module
holds the ones under `renderer.renderer_lib.digest_job`,
the claim and declared-Secret files of a builder role, and the monitoring route without
the bridge address.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_job_shapes_match_templates.py
"""

import functools
import json
from pathlib import Path

import pytest

from lib import yaml_fast
from lib.k8s_roles import CLAIM_TEMPLATE, SECRET_TEMPLATE
from lib.repo_paths import K8S_ROLES
from renderer.builders import edge
from renderer.builders import role as builder_role
from renderer.renderer_lib.cluster import (
    role_context,
)
from renderer.renderer_lib.digest_job import digest_job, verify_sa
from renderer.renderer_lib.environment import loader_name, render_file, renderer_env
from renderer.shadow_diff import stub_vars


@functools.cache
def _context(role: str) -> dict:
    return role_context(role, stub_vars())[0]


def _same(built: object, rendered: object) -> bool:
    return json.dumps(built) == json.dumps(rendered)


def _inline(tmp_path: Path, ctx: dict, text: str) -> list:
    """The documents of `text`, a template that calls shared macros, rendered with `ctx`."""
    (tmp_path / "inline.yaml.j2").write_text(text)
    env = renderer_env(tmp_path, ctx)
    return [
        d for d in yaml_fast.safe_load_all(render_file(env, "inline.yaml.j2", ctx)) if d
    ]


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
              env=env, sa='widget-verify', configmap='widget-script', container='seed',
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
        *digest_job(
            ctx, "widget-verify", "check.py", "print(1)\n", head, env, verify_legs=True
        ),
        *digest_job(
            ctx,
            "widget-seed",
            "seed.py",
            "print(2)\n",
            head,
            env,
            sa="widget-verify",
            configmap="widget-script",
            container="seed",
            annotations={"homelab/job-kind": "mutation"},
        ),
        verify_sa(ctx, "widget-verify"),
    ]
    assert _same(built, _inline(tmp_path, ctx, _JOBS))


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
