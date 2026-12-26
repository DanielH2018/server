"""vault_server.py's real ASGI app: which requests it answers without a token, that its
tools leave the event loop free while they read the vault, and what a failed call reports.

The requests are raw ASGI scopes rather than an HTTP client's, because a client normalises
`/health/../mcp` and `//mcp` before they leave it, and uvicorn hands the app the path as sent.
"""

import asyncio
import importlib
import json
import sys
import threading
import types

import pytest
from mcp import Client
from mcp.types import TextContent

RESOURCE = "https://vault-mcp.example.com/mcp"
ISSUER = "https://auth.example.com"
METADATA = "/.well-known/oauth-protected-resource"
BARE_CHALLENGE = (
    'Bearer resource_metadata="https://vault-mcp.example.com'
    '/.well-known/oauth-protected-resource/mcp"'
)


def _import_server(env, vault_dir, hosts=""):
    env.setenv("VAULT_MCP_RESOURCE_URL", RESOURCE)
    env.setenv("VAULT_MCP_ISSUER", ISSUER)
    env.setenv("VAULT_MCP_JWKS_URL", "https://auth.local.example.com/jwks.json")
    env.setenv("VAULT_MCP_OPERATOR_SUB", "operator")
    env.setenv("VAULT_MCP_ROOT", str(vault_dir))
    env.setenv("VAULT_MCP_EXCLUDE_PATHS", "Private")
    env.setenv("MCP_HOSTS", hosts)
    sys.modules.pop("vault_server", None)
    return importlib.import_module("vault_server")


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    with pytest.MonkeyPatch.context() as env:
        yield _import_server(env, tmp_path_factory.mktemp("vault")).build_app()
    sys.modules.pop("vault_server", None)


async def _send(app, method, path, headers=(), body=b""):
    messages = []
    body_sent = False

    async def receive():
        nonlocal body_sent
        if body_sent:
            return {"type": "http.disconnect"}
        body_sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"vault-mcp.example.com"), *headers],
        "client": ("203.0.113.9", 40000),
        "server": ("vault-mcp.example.com", 443),
    }
    await app(scope, receive, send)
    (start,) = [m for m in messages if m["type"] == "http.response.start"]
    return start["status"], {k.decode(): v.decode() for k, v in start["headers"]}


def _request(app, method, path):
    """The status and headers `app` answers a request for `path` with, no credentials sent."""
    return asyncio.run(_send(app, method, path))


@pytest.mark.parametrize("path", ["/health", f"{METADATA}/mcp", METADATA])
def test_health_and_the_metadata_answer_a_get_without_a_token(app, path):
    status, _ = _request(app, "GET", path)
    assert status == 200


def test_the_jwks_health_answers_without_a_token_by_whether_the_keys_are_fetched(app):
    assert _request(app, "GET", "/health/jwks")[0] == 503
    keys = sys.modules["vault_server"].OAUTH.keys
    keys.fetch = dict
    assert keys.refresh()
    assert _request(app, "GET", "/health/jwks")[0] == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/mcp"),
        ("GET", "/mcp"),
        ("POST", "/mcp/"),
        ("POST", "//mcp"),
        ("GET", "/HEALTH"),
        ("GET", "/health/"),
        ("GET", "/health/jwksx"),
        ("GET", "/health/jwks/../mcp"),
        ("GET", "/health/../mcp"),
        ("POST", "/health"),
        ("POST", METADATA),
    ],
)
def test_every_other_request_without_a_token_gets_the_challenge(app, method, path):
    status, headers = _request(app, method, path)
    assert (status, headers.get("www-authenticate")) == (401, BARE_CHALLENGE)


@pytest.mark.parametrize(
    ("tool", "arguments", "result"),
    [
        ("search", {}, []),
        ("read_note", {"path": "x"}, {}),
        ("list_folder", {}, []),
        ("recent_notes", {}, []),
        ("backlinks", {"path": "x"}, []),
        ("create_note", {"path": "x", "text": "y"}, {}),
        ("append_to_note", {"path": "x", "text": "y"}, {}),
    ],
)
def test_a_tool_reads_the_vault_off_the_event_loop(
    app, monkeypatch, tool, arguments, result
):
    server = sys.modules["vault_server"]
    loop_ran = threading.Event()
    seen_during_read = []

    def slow_read(*args, **kwargs):
        seen_during_read.append(loop_ran.wait(timeout=2))
        return result

    monkeypatch.setattr(server.VAULT, tool, slow_read)

    async def call_while_the_loop_ticks():
        asyncio.get_running_loop().call_soon(loop_ran.set)
        await server.mcp.call_tool(tool, arguments)

    asyncio.run(call_while_the_loop_ticks())
    assert seen_during_read == [True]


def test_only_the_write_tools_are_marked_as_changing_the_vault(app):
    server = sys.modules["vault_server"]
    tools = asyncio.run(server.mcp.list_tools())
    writes = {t.name for t in tools if not t.annotations.read_only_hint}
    assert writes == {"create_note", "append_to_note", "replace_section", "move_note"}
    assert len(tools) == 9
    destructive = {t.name for t in tools if t.annotations.destructive_hint}
    assert destructive == {"replace_section", "move_note"}


def _client_error(tool, arguments):
    """The text an MCP client reads from a call that must fail."""

    async def call():
        async with Client(sys.modules["vault_server"].mcp) as client:
            return await client.call_tool(tool, arguments)

    result = asyncio.run(call())
    assert result.is_error
    (content,) = result.content
    assert isinstance(content, TextContent)
    return content.text


@pytest.mark.usefixtures("app")
def test_a_hidden_note_and_a_missing_one_tell_the_client_the_same():
    private = sys.modules["vault_server"].VAULT.root / "Private"
    private.mkdir()
    (private / "real.md").write_text("secret")
    for path in ("Private/real.md", "absent.md"):
        assert _client_error("read_note", {"path": path}) == (
            f"Error executing tool read_note: no note or folder at {path!r}"
        )


@pytest.mark.usefixtures("app")
def test_a_refused_write_tells_the_client_why():
    (sys.modules["vault_server"].VAULT.root / "taken.md").write_text("# A\n")
    create = _client_error("create_note", {"path": "taken.md", "text": "x"})
    assert "a note already exists at 'taken.md'" in create
    replace = _client_error(
        "replace_section", {"path": "taken.md", "heading": "B", "text": "x"}
    )
    assert "'taken.md' has no heading 'B'" in replace


@pytest.mark.usefixtures("app")
def test_a_crash_tells_the_client_only_the_tool_name(monkeypatch):
    def crash(path):
        raise ValueError("internal detail")

    monkeypatch.setattr(sys.modules["vault_server"].VAULT, "read_note", crash)
    error = _client_error("read_note", {"path": "x"})
    assert error == "Error executing tool read_note"


@pytest.fixture
def post_signed_in(tmp_path, monkeypatch, caplog):
    """POSTs a body to `/mcp` of a server whose OAuth check passes every request."""
    previous = sys.modules.get("vault_server")
    server = _import_server(monkeypatch, tmp_path, hosts="vault-mcp.example.com")
    app = server.build_app()
    monkeypatch.setattr(
        server, "OAUTH", types.SimpleNamespace(challenge=lambda authorization: None)
    )
    caplog.set_level("WARNING", logger=server.__name__)
    headers = [
        (b"authorization", b"Bearer not-a-real-token"),
        (b"accept", b"application/json, text/event-stream"),
        (b"content-type", b"application/json"),
    ]

    def post(body):
        async def in_lifespan():
            async with server.mcp.session_manager.run():
                return await _send(app, "POST", "/mcp", headers, body)

        return asyncio.run(in_lifespan())

    yield post
    sys.modules.pop("vault_server", None)
    if previous is not None:
        sys.modules["vault_server"] = previous


def _logged_400s(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("400 ")]


def test_a_400_logs_the_transport_headers_and_method_but_not_the_token(
    post_signed_in, caplog
):
    status, _ = post_signed_in(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
    )
    assert (status, _logged_400s(caplog)) == (
        400,
        [
            "400 for POST /mcp: session id absent, method 'tools/list', "
            "accept 'application/json, text/event-stream', "
            "content-type 'application/json', mcp-protocol-version ''; "
            "server said 'Bad Request: Missing session ID'"
        ],
    )
    assert "not-a-real-token" not in caplog.text


def test_a_400_for_an_unparseable_body_logs_the_parse_error(post_signed_in, caplog):
    status, _ = post_signed_in(b"{not json")
    assert (status, _logged_400s(caplog)) == (
        400,
        [
            "400 for POST /mcp: session id absent, method 'unparseable', "
            "accept 'application/json, text/event-stream', "
            "content-type 'application/json', mcp-protocol-version ''; "
            "server said 'Parse error'"
        ],
    )
