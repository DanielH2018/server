"""The shapes of a role with sidecars and Jobs write what their shared templates write.

`test_builder_shapes_match_templates.py` holds the workload and edge shapes. This module
holds the ones under `renderer.builders.servarr` and `renderer.builders.job`, the claim and
declared-Secret files of a builder role, and the monitoring route without the bridge address.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_job_shapes_match_templates.py
"""

import functools
import json
from pathlib import Path
from typing import Any

import pytest

from lib import yaml_fast
from lib.k8s_roles import CLAIM_TEMPLATE, SECRET_TEMPLATE
from lib.repo_paths import BUILDER_FILE, K8S_ROLES
from lib.tag_kinds import VERIFY
from renderer.builders import edge, job, servarr
from renderer.builders import role as builder_role
from renderer.builders.payload import role_file
from renderer.builders.secret import SecretRef
from renderer.renderer_lib.cluster import (
    FLUX_JOB_CONNECT,
    flux_job_image,
    render_tag,
    role_context,
)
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
            {"additional_metrics": True, "allowed_hosts_extra": "10.43.0.9"},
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


def _digest_job(*args, **kwargs):
    """sonarr's own `digest_job`, loaded as `role.build` loads the builder."""
    path = K8S_ROLES / "sonarr" / BUILDER_FILE
    module: dict[str, Any] = {"__name__": "k8s_role_builder.sonarr"}
    exec(compile(path.read_text(), str(path), "exec"), module)
    return module["digest_job"](*args, **kwargs)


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
        *_digest_job(
            ctx, "widget-verify", "check.py", "print(1)\n", head, env, verify_legs=True
        ),
        *_digest_job(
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
    seed = servarr.notification_seed(
        ctx,
        role_file(ctx, "defaults/main.yml", role="arr-notification"),
        role_file(ctx, "files/seed_arr_notification.py", role="arr-notification"),
        digest,
    )
    built = [servarr.notification_secret(ctx), *_digest_job(ctx, **seed._asdict())]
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


def test_a_secret_has_no_digest():
    """`digest8` hashes what it is given as it is, so a `SecretRef` raises and never hashes."""
    with pytest.raises(TypeError):
        job.digest8([{"value": SecretRef("hunter2")}])


@pytest.mark.parametrize(
    ("extra", "tail"),
    [
        (None, ""),
        ("", ""),
        ("10.43.0.9", ",10.43.0.9"),
        ("10.43.0.9,10.43.0.10", ",10.43.0.9,10.43.0.10"),
    ],
)
def test_the_allowed_hosts_end_with_the_extra_text_and_no_empty_entry(extra, tail):
    ctx = {
        "container_item": {"name": "sonarr"},
        "k8s_namespace": "homelab",
        "domain": "example.com",
        "k8s_public_route": False,
    }
    assert servarr.allowed_hosts(ctx, "sonarr", extra) == (
        "sonarr,sonarr.homelab,sonarr.homelab.svc,sonarr.homelab.svc.cluster.local,"
        "sonarr.local.example.com" + tail
    )
