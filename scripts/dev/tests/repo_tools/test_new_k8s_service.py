"""The k3s scaffolder writes a role that renders, and an entry the inventory can still parse.

WHY THIS EXISTS. `new_k8s_service.py` is step 1 of the `new-k8s-service` skill, so its output
is the starting point every new service inherits. A generated Deployment that fails to
render, or an entry appended where `containers_list` no longer parses, is a failure the
author meets only after they have already written the rest of the service.

The rendering half runs the generated `builder.py` through `renderer.builders.role.build`, the
renderer's own builder path, so what these tests accept cannot drift from what a render
accepts.

Run: uv run pytest scripts/dev/tests/repo_tools/test_new_k8s_service.py
"""

import pytest

from lib import yaml_fast
from lib.estate import host_vars, shared_vars
from lib.k8s_roles import (
    resolved_manifest_files,
)
from lib.inventory_lists import K8S_HOST
from lib.json_types import as_object, as_object_list
from lib.k8s_context import resolve_vars
from lib.render_guard import BASE_CONTEXT
from renderer.builders import role

from dev import new_k8s_service as scaffold

_IMAGE = "ghcr.io/example/widget:1.0.0@sha256:" + "a" * 64


@pytest.fixture
def args():
    return scaffold.parse_args(
        [
            "widget",
            "--image",
            _IMAGE,
            "--port",
            "8080",
            "--public",
            "--authelia",
            "one_factor",
            "--uid",
            "101",
        ]
    )


def _built(args, tmp_path) -> dict[str, list[dict]]:
    """Scaffold the role into `tmp_path` and run its builder on the context a render gives it."""
    scaffold.write_role(args, tmp_path)
    base = {
        **BASE_CONTEXT,
        **shared_vars(),
        **host_vars(K8S_HOST),
        "role_path": str(tmp_path / args.name),
    }
    ctx = resolve_vars(base, base)
    ctx.update(_defaults(args))
    ctx["container_item"] = _entry(args)
    return role.build(tmp_path / args.name, ctx)


def _deployment(args, tmp_path) -> dict:
    (doc,) = _built(args, tmp_path)["deployment.yaml"]
    assert doc["kind"] == "Deployment"
    return doc


def _defaults(args) -> dict:
    return as_object(
        yaml_fast.safe_load(
            scaffold.defaults_main(
                args.name, args.image, args.autodeploy, args.autodeploy_reason, args.uid
            )
        ),
        "defaults/main.yml",
    )


def test_the_generated_deployment_renders_with_a_uid_and_a_pull_policy(args, tmp_path):
    defaults = _defaults(args)
    assert defaults["widget_k8s_uid"] == 101
    assert defaults["widget_k8s_image"] == _IMAGE
    assert defaults["k8s_autodeploy"] is True

    pod = _deployment(args, tmp_path)["spec"]["template"]["spec"]
    assert pod["securityContext"]["runAsUser"] == 101, (
        "the pod pins no runAsUser, so the generated role fails "
        "test_every_asserting_container_pins_a_uid out of the box"
    )
    container = pod["containers"][0]
    assert container["securityContext"]["runAsNonRoot"] is True
    assert container["ports"][0]["containerPort"] == 8080
    assert container["imagePullPolicy"] == "IfNotPresent"


def _entry(args) -> dict:
    return as_object_list(
        yaml_fast.safe_load(
            scaffold.entry_lines(
                args.name,
                args.port,
                args.hostname,
                args.route,
                auth_tier=args.authelia,
                auth_exempt=args.auth_exempt,
                home_only=args.home_only,
            )
        ),
        "containers_list entry",
    )[0]


def test_the_builder_writes_each_shared_default_the_entry_earns(args, tmp_path):
    """The render refuses a builder that leaves out a file the entry's `port` or `hostname` earns."""
    # fact: .claude/skills/new-k8s-service/SKILL.md#1. The role — scaffold it, do not copy a sibling
    built = _built(args, tmp_path)
    earned = resolved_manifest_files("widget", tmp_path, _entry(args))
    assert earned == {"service.yaml", "ingressroute.yaml"}
    assert built.keys() == {"deployment.yaml", *earned}
    routes = [
        doc for doc in built["ingressroute.yaml"] if doc["kind"] == "IngressRoute"
    ]
    assert routes, "the routed entry wrote no IngressRoute"


def test_an_unrouted_service_gets_no_ingressroute_and_no_hostname(tmp_path):
    args = scaffold.parse_args(
        ["widget", "--image", _IMAGE, "--port", "9000", "--no-route"]
    )
    entry = _entry(args)
    built = _built(args, tmp_path)
    assert resolved_manifest_files("widget", tmp_path, entry) == {"service.yaml"}
    assert built.keys() == {"deployment.yaml", "service.yaml"}
    assert "hostname" not in entry
    assert "auth_tier" not in entry


def test_authelia_writes_the_named_tier(args):
    assert _entry(args) == {
        "name": "widget",
        "hostname": "widget",
        "port": 8080,
        "auth_tier": "one_factor",
    }


def test_home_only_keeps_the_entry_off_the_public_domain():
    args = scaffold.parse_args(
        ["widget", "--image", _IMAGE, "--port", "1", "--home-only"]
    )
    assert _entry(args)["public_route"] is False


def test_a_service_whose_reach_is_not_named_is_refused(capsys):
    with pytest.raises(SystemExit):
        scaffold.parse_args(["widget", "--image", _IMAGE, "--port", "1"])
    assert "--public --home-only --no-route is required" in capsys.readouterr().err


def test_a_routed_service_is_gated_at_two_factor_by_default():
    args = scaffold.parse_args(["widget", "--image", _IMAGE, "--port", "1", "--public"])
    assert _entry(args)["auth_tier"] == "two_factor"


def test_auth_exempt_writes_the_reason_and_no_tier():
    args = scaffold.parse_args(
        [
            "widget",
            "--image",
            _IMAGE,
            "--port",
            "1",
            "--public",
            "--auth-exempt",
            "apps: no SSO",
        ]
    )
    entry = _entry(args)
    assert entry["auth_exempt"] == "apps: no SSO"
    assert "auth_tier" not in entry


def test_the_entry_lands_inside_containers_list(tmp_path):
    """The bug the first run hit: appended at the end of the file, it parses as nothing."""
    box = tmp_path / "daniel-box.yml"
    box.write_text(
        "---\nk8s_namespace: homelab\ncontainers_list:\n"
        "  - name: alpha\n    port: 1\n"
        "\n# A comment above the next key.\nrenovate_agent_enabled: true\n"
    )
    scaffold.append_entry(box, scaffold.entry_lines("widget", 8080, "widget", False))
    loaded: dict = as_object(yaml_fast.safe_load(box.read_text()), "daniel-box.yml")
    assert [c["name"] for c in loaded["containers_list"]] == ["alpha", "widget"]
    assert loaded["renovate_agent_enabled"] is True


def test_the_entry_lands_ahead_of_a_sorts_last_role_and_its_comment(tmp_path):
    """netpol-baseline sorts last, so an entry written after it breaks the hand-order test."""
    box = tmp_path / "daniel-box.yml"
    box.write_text(
        "---\ncontainers_list:\n"
        "  - name: alpha\n"
        "  # Deploys LAST.\n  - name: netpol-baseline\n"
        "has_gitops: true\n"
    )
    scaffold.append_entry(box, scaffold.entry_lines("widget", 8080, "widget", False))
    text = box.read_text()
    loaded: dict = as_object(yaml_fast.safe_load(text), "daniel-box.yml")
    assert [c["name"] for c in loaded["containers_list"]] == [
        "alpha",
        "widget",
        "netpol-baseline",
    ]
    assert "  # Deploys LAST.\n  - name: netpol-baseline\n" in text


def test_a_tag_only_image_is_refused_at_the_command_line(capsys):
    with pytest.raises(SystemExit):
        scaffold.parse_args(
            [
                "widget",
                "--image",
                "ghcr.io/example/widget:1.0.0",
                "--port",
                "1",
                "--public",
            ]
        )
    assert "repo:tag@sha256:" in capsys.readouterr().err


def test_an_autodeploy_reason_with_a_quote_parses_back(args):
    args.autodeploy_reason = 'its "latest" tag moves: 100% of the time'
    assert _defaults(args)["k8s_autodeploy_reason"] == args.autodeploy_reason
