"""What the builder library refuses and what it leaves off, which no render exercises alone.

A role's render covers a library shape only through the roles that call it, so a change that
stops a shape refusing or leaving something out passes every render. Each test here calls
the shape directly.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_library_refusals.py
"""

import pytest

from renderer.builders import edge, workload

_HOST_BACKED = {
    "k8s_namespace": "homelab",
    "k8s_node_client_ip": "192.0.2.10",
    "container_item": {"name": "widget", "port": 8080, "host_backed": True},
}


def test_a_security_context_for_a_root_container_is_refused():
    with pytest.raises(ValueError, match="a root container"):
        workload.hardened_security_context(run_as_user=0)
    assert workload.hardened_security_context(run_as_user=1000)["runAsUser"] == 1000


def test_the_default_service_refuses_a_host_backed_entry():
    with pytest.raises(ValueError, match="host_backed"):
        edge.default_service(_HOST_BACKED)


def test_a_caller_fence_with_no_caller_is_refused():
    with pytest.raises(ValueError, match="the widget fence names no caller"):
        edge.networkpolicy(_HOST_BACKED, "widget", 8080, [])


def test_a_host_backed_service_has_no_selector():
    service, endpoints = edge.host_service(_HOST_BACKED)
    assert "selector" not in service["spec"]
    assert endpoints["endpoints"][0]["addresses"] == ["192.0.2.10"]
