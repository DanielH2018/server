"""Every homelab-mcp tool waits on its backend in a worker thread, through the real MCP SDK.

app.py imports `obs_api` by the bare name the image gives it, so the repo's copy under
`scripts/diagnostics/probe_lib` takes that name for the import.
"""

import asyncio
import importlib
import sys
import threading

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from diagnostics.probe_lib import obs_api

TOOL_CALLS = {
    "query_metric": {"promql": "up"},
    "query_logs": {"logql": '{job="x"}'},
    "scrape_targets": {},
    "list_pods": {},
    "workload_status": {},
    "list_nodes": {},
    "pod_logs": {"name": "p"},
    "list_containers": {},
    "container_status": {"name": "c"},
    "service_health": {"name": "c"},
    "container_logs": {"name": "c"},
    "disk_health": {},
    "cert_expiry": {"host": "n8n.example.com"},
    "ha_state": {"entity_id": "light.desk"},
    "host_overview": {},
    "top_containers": {},
    "claude_code_usage": {},
    "claude_code_events": {},
    "read_file": {"path": "k8s/x.yml"},
    "list_files": {},
}


class _BackendCalled(Exception):
    pass


@pytest.fixture(scope="module")
def app():
    with pytest.MonkeyPatch.context() as env:
        env.setitem(sys.modules, "obs_api", obs_api)
        env.setenv("HOMELAB_MCP_TOKEN", "t" * 32)
        env.setenv("DOCKER_PROXY_URL", "http://docker-proxy:2375")
        env.setenv("CLAUDE_LOKI_URL", "http://claude-loki:3100")
        env.setenv("CERT_EXPIRY_DOMAINS", "example.com")
        sys.modules.pop("app", None)
        yield importlib.import_module("app")
    sys.modules.pop("app", None)


def test_every_registered_tool_has_a_call(app):
    tools = asyncio.run(app.mcp.list_tools())
    assert {tool.name for tool in tools} == TOOL_CALLS.keys()


@pytest.mark.parametrize("tool", TOOL_CALLS)
def test_a_tool_waits_on_its_backend_off_the_event_loop(app, monkeypatch, tool):
    # fact: k8s/roles/homelab-mcp/CLAUDE.md#A tool is a plain `def`, because an `async def` tool runs on the event loop and must not block
    loop_ran = threading.Event()
    seen_during_wait = []

    def slow_backend(*args, **kwargs):
        seen_during_wait.append(loop_ran.wait(timeout=2))
        raise _BackendCalled

    monkeypatch.setattr(app.obs_api, "get_json", slow_backend)
    monkeypatch.setattr(app, "_kube_get", slow_backend)
    monkeypatch.setattr(app._client, "get", slow_backend)
    monkeypatch.setattr(app.socket, "create_connection", slow_backend)
    monkeypatch.setattr(app.safe_reads, "resolve_within_jail", slow_backend)

    async def call_while_the_loop_ticks():
        asyncio.get_running_loop().call_soon(loop_ran.set)
        await app.mcp.call_tool(tool, TOOL_CALLS[tool])

    with pytest.raises(ToolError) as raised:
        asyncio.run(call_while_the_loop_ticks())
    assert isinstance(raised.value.__cause__, _BackendCalled)
    assert seen_during_wait == [True]
