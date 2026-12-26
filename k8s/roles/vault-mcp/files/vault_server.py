"""vault-mcp: MCP server over the Obsidian vault livesync-cli mirrors into /vault.

Streamable-HTTP MCP server. Five tools read. Two write by adding text: `create_note` makes a
new note and `append_to_note` adds to the end of one. Two change existing text:
`replace_section` rewrites one heading's section and `move_note` moves a note and fixes the
links to it. No tool deletes a note. livesync-cli pushes a write to every Obsidian device. A
device's LiveSync history undoes a bad one, to a version that device had already downloaded.
Every request except a GET of `/health`, `/health/jwks` or the protected-resource metadata
needs an Authelia access token, which oauth_resource.py checks; one without gets 401 and the
challenge claude.ai's connector follows to sign in.
`/health/jwks` answers 503 while Authelia's signing keys are stale, for blackbox to probe.
An authenticated request answered 400 logs a warning naming its transport headers, its JSON-RPC
method and the server's reason, never its body or token, so a refused MCP handshake explains
itself.
The hide rule, every read and both writes live in vault_notes.py; this file is the wiring.

Usage:

    python app.py

Takes no arguments. The image runs it as the container command, and it serves MCP over HTTP
until killed. `-h` and `--help` print this text and exit 0.

Environment:

    VAULT_MCP_RESOURCE_URL   the connector URL, which every token's `aud` must hold (required)
    VAULT_MCP_ISSUER         Authelia's public issuer, every token's `iss` (required)
    VAULT_MCP_JWKS_URL       where Authelia publishes its signing keys (required)
    VAULT_MCP_OPERATOR_SUB   the operator's Authelia `sub`, every token's `sub` (required)
    VAULT_MCP_ROOT           the vault directory (default /vault)
    VAULT_MCP_EXCLUDE_PATHS  newline-separated folders hidden from every tool, beside the
                             hidden-segment rule vault_notes.py builds in (required; exits
                             without it, and an empty value hides no folder and logs a
                             warning)
    MCP_HOSTS                space-separated hostnames Traefik forwards, allowlisted for the
                             transport
    PORT                     TCP port to listen on (default 8000)
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if __name__ == "__main__":
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print((__doc__ or "").strip())
        sys.exit(0)

from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, PlainTextResponse

import safe_reads
import vault_notes
import oauth_resource
from refusing_server import RefusingServer

if TYPE_CHECKING:
    from starlette.applications import Starlette
    from starlette.middleware.base import RequestResponseEndpoint
    from starlette.requests import Request
    from starlette.responses import Response
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

_log = logging.getLogger(__name__)

OAUTH = oauth_resource.ResourceServer.from_env()
HOSTS = os.environ.get("MCP_HOSTS", "").split()
VAULT = vault_notes.Vault(
    Path(os.environ.get("VAULT_MCP_ROOT", "/vault")),
    vault_notes.exclude_paths_from_env(),
)

_allowed = [safe_reads.allowed_hosts_and_origins(host) for host in HOSTS]
mcp = RefusingServer(
    "vault", refusals=(vault_notes.NoteNotFound, vault_notes.WriteRefused)
)
_transport_security = (
    TransportSecuritySettings(
        allowed_hosts=list(dict.fromkeys(h for hosts, _ in _allowed for h in hosts)),
        allowed_origins=[o for _, origins in _allowed for o in origins],
    )
    if HOSTS
    else None
)


_READS = ToolAnnotations(read_only_hint=True)
_ADDS = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False
)
_CHANGES = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False
)


@mcp.tool(annotations=_READS)
def search(
    query: str = "", tag: str = "", path: str = "", limit: int = 20
) -> list[dict]:
    """Full-text search of the vault's notes; every word of `query` must appear.

    `tag` keeps notes with that tag (or a nested child tag), `path` keeps notes under that
    folder. Returns each match's path, title and a snippet, best match first.
    """
    return VAULT.search(query, tag=tag, path=path, limit=limit)


@mcp.tool(annotations=_READS)
def read_note(path: str) -> dict:
    """One note's body, frontmatter, tags and outgoing links, by its vault-relative path."""
    return VAULT.read_note(path)


@mcp.tool(annotations=_READS)
def list_folder(path: str = "") -> list[dict]:
    """The folders, notes and other files directly inside a vault folder (root by default)."""
    return VAULT.list_folder(path)


@mcp.tool(annotations=_READS)
def recent_notes(limit: int = 20) -> list[dict]:
    """The most recently modified notes, newest first."""
    return VAULT.recent_notes(limit)


@mcp.tool(annotations=_READS)
def backlinks(path: str) -> list[dict]:
    """The notes that link to the note at `path`."""
    return VAULT.backlinks(path)


# DECIDED: a write may add text, replace one section or move a note; no tool deletes a note
# or overwrites a whole one. (ADR-0049)
@mcp.tool(annotations=_ADDS)
def create_note(path: str, text: str) -> dict:
    """Creates a new Obsidian note at `path` holding `text`; never overwrites a note.

    Makes any missing folders. Refuses when a note already exists at `path`. The new note
    syncs to every Obsidian device.
    """
    return VAULT.create_note(path, text)


@mcp.tool(annotations=_ADDS)
def append_to_note(path: str, text: str) -> dict:
    """Adds `text` to the end of the existing Obsidian note at `path`, on a new line.

    Changes none of the note's existing text. The edit syncs to every Obsidian device.
    """
    return VAULT.append_to_note(path, text)


@mcp.tool(annotations=_CHANGES)
def replace_section(path: str, heading: str, text: str) -> dict:
    """Overwrites the text under one heading of an existing Obsidian note with `text`.

    `heading` is the heading's title, or its full line with `#` marks to pick the level. The
    section ends at the next heading of the same or a higher level. Keeps the heading line
    and the other sections. Refuses when no heading or several match. Returns the replaced
    text as `previous`. The edit syncs to every Obsidian device.
    """
    return VAULT.replace_section(path, heading, text)


@mcp.tool(annotations=_CHANGES)
def move_note(path: str, new_path: str) -> dict:
    """Moves or renames an existing Obsidian note, and rewrites the links the move breaks.

    Edits every note whose body links to the moved note, and the moved note's own relative
    links, so each link resolves to the same note as before. Refuses when `new_path` is
    taken. Returns the notes it relinked. Every edit syncs to every Obsidian device.
    """
    return VAULT.move_note(path, new_path)


_OPEN_PATHS = frozenset({"/health", "/health/jwks", *OAUTH.metadata_paths()})


class _OAuth(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        if request.method == "GET" and request.url.path in _OPEN_PATHS:
            return await call_next(request)
        challenge = await run_in_threadpool(
            OAUTH.challenge, request.headers.get("authorization")
        )
        if challenge:
            return PlainTextResponse(
                "Unauthorized",
                status_code=401,
                headers={"WWW-Authenticate": challenge},
            )
        return await call_next(request)


_LOGGED_HEADERS = ("accept", "content-type", "mcp-protocol-version")
_LOGGED_LENGTH = 120


def _jsonrpc_method(body: bytes) -> str:
    try:
        message = json.loads(body)
    except ValueError:
        return "unparseable"
    if isinstance(message, list):
        return "batch"
    if isinstance(message, dict) and isinstance(message.get("method"), str):
        return message["method"][:_LOGGED_LENGTH]
    return "none"


def _refusal_reason(body: bytes) -> str:
    """The first line of the server's own 400 message, whose later lines can quote the body."""
    text = body.decode(errors="replace")
    try:
        reason = json.loads(text)["error"]["message"]
    except ValueError, KeyError, TypeError:
        reason = text
    return str(reason).partition("\n")[0][:_LOGGED_LENGTH]


class _LogBadRequests:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        body = bytearray()
        refusal = bytearray()
        status = None

        async def tee_receive() -> Message:
            message = await receive()
            if message["type"] == "http.request":
                body.extend(message.get("body", b""))
            return message

        async def watch_send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body" and status == 400:
                refusal.extend(message.get("body", b""))
            await send(message)

        await self.app(scope, tee_receive, watch_send)
        if status != 400:
            return
        headers = Headers(scope=scope)
        _log.warning(
            "400 for %s %s: session id %s, method %r, %s; server said %r",
            scope["method"],
            scope["path"][:_LOGGED_LENGTH],
            "sent" if "mcp-session-id" in headers else "absent",
            _jsonrpc_method(bytes(body)),
            ", ".join(
                f"{name} {headers.get(name, '')[:_LOGGED_LENGTH]!r}"
                for name in _LOGGED_HEADERS
            ),
            _refusal_reason(bytes(refusal)),
        )


def _jwks_health(_request: Request) -> Response:
    if OAUTH.keys.fresh():
        return PlainTextResponse("ok")
    return PlainTextResponse("stale", status_code=503)


def build_app() -> Starlette:
    app = mcp.streamable_http_app(transport_security=_transport_security)
    app.add_middleware(_LogBadRequests)
    app.add_middleware(_OAuth)
    app.add_route("/health", lambda request: PlainTextResponse("ok"), methods=["GET"])
    app.add_route("/health/jwks", _jwks_health, methods=["GET"])
    for path in OAUTH.metadata_paths():
        app.add_route(
            path, lambda request: JSONResponse(OAUTH.metadata()), methods=["GET"]
        )
    return app


if __name__ == "__main__":
    import uvicorn

    OAUTH.keys.start()
    uvicorn.run(build_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
