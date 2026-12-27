"""homelab-mcp's app through the real MCP SDK: the token it asks for, its tools' threading and
what a failed call reports.

Every tool waits on its backend in a worker thread. A refusal reaches the client with its
reason, and a crash with the tool's name alone.

app.py imports `obs_api` by the bare name the image gives it, so the repo's copy under
`scripts/diagnostics/probe_lib` takes that name for the import.
"""

import asyncio
import importlib
import sys
import threading

import httpx
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import TextContent
from starlette.testclient import TestClient

from lib import obs_api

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


def test_a_request_without_the_token_is_refused_and_health_needs_none(app):
    with TestClient(app.build_app(), base_url="http://127.0.0.1:8000") as client:
        assert client.post("/mcp").status_code == 401
        token = {"Authorization": f"Bearer {app.TOKEN}"}
        assert client.post("/mcp", headers=token).status_code != 401
        assert client.get("/health").status_code == 200


def test_pod_logs_returns_no_credential_a_pod_printed(app, monkeypatch):
    line = "Torznab failed: http://prowlarr:9696/21/api?t=search&apikey={}&limit=100"
    answer = httpx.Response(200, text=line.format("f" * 32))
    monkeypatch.setattr(app, "_kube_get", lambda path, params: answer)
    assert app.pod_logs("sonarr-0") == line.format("<redacted>")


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


def _client_error(app, tool, arguments):
    """The text an MCP client reads from a call that must fail."""

    async def call():
        async with Client(app.mcp) as client:
            return await client.call_tool(tool, arguments)

    result = asyncio.run(call())
    assert result.is_error
    (content,) = result.content
    assert isinstance(content, TextContent)
    return content.text


@pytest.mark.parametrize(
    ("tool", "arguments", "reason"),
    [
        ("pod_logs", {"name": "a/b"}, "invalid pod name"),
        ("read_file", {"path": "big.txt"}, "file exceeds 256KB read cap"),
        ("read_file", {"path": "../x"}, "path escapes the jail"),
        ("list_containers", {}, "container tools are dark"),
        ("claude_code_events", {}, "CLAUDE_LOKI_URL is unset"),
    ],
)
def test_a_refusal_tells_the_client_why(
    app, monkeypatch, tmp_path, tool, arguments, reason
):
    (tmp_path / "big.txt").write_bytes(b"x" * (app.FILE_MAX_BYTES + 1))
    monkeypatch.setattr(app, "FILE_ROOT", tmp_path)
    monkeypatch.setattr(app, "DOCKER_PROXY", "")
    monkeypatch.setattr(app, "CLAUDE_LOKI", "")
    assert reason in _client_error(app, tool, arguments)


def test_a_malformed_backend_answer_tells_the_client_only_the_tool_name(
    app, monkeypatch
):
    # fact: k8s/roles/homelab-mcp/CLAUDE.md#A tool raises `ToolRefused` to tell the client why, and any other exception stays hidden
    monkeypatch.setattr(app.obs_api, "get_json", lambda url: {"data": None})
    error = _client_error(app, "query_metric", {"promql": "up"})
    assert error == "Error executing tool query_metric"
