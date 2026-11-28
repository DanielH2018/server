"""vault-mcp: read-only MCP server over the Obsidian vault livesync-cli mirrors into /vault.

Streamable-HTTP MCP server. Every tool is a read. The vault claim is mounted read-only, so no
code path here can write a note. Every request except a GET of `/health`, `/health/jwks` or
the protected-resource metadata needs an Authelia access token, which oauth_resource.py checks;
one without gets 401 and the challenge claude.ai's connector follows to sign in.
`/health/jwks` answers 503 while Authelia's signing keys are stale, for blackbox to probe.
The hide rule and every read live in vault_notes.py; this file is the wiring.

Usage:

    python app.py

Takes no arguments. The image runs it as the container command, and it serves MCP over HTTP
until killed. `-h` and `--help` print this text and exit 0.

Environment:

    VAULT_MCP_RESOURCE_URL   the connector URL, which every token's `aud` must hold (required)
    VAULT_MCP_ISSUER         Authelia's public issuer, every token's `iss` (required)
    VAULT_MCP_JWKS_URL       where Authelia publishes its signing keys (required)
    VAULT_MCP_ROOT           the vault directory (default /vault)
    VAULT_MCP_EXCLUDE_PATHS  newline-separated folders hidden from every tool, beside the
                             hidden-segment rule vault_notes.py builds in (required; exits
                             without it, and an empty value hides no folder and logs a
                             warning)
    MCP_HOSTS                space-separated hostnames Traefik forwards, allowlisted for the
                             transport
    PORT                     TCP port to listen on (default 8000)
"""

# pyright: reportMissingImports=false

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if __name__ == "__main__":
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print((__doc__ or "").strip())
        sys.exit(0)

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, PlainTextResponse

import safe_reads
import vault_notes
import oauth_resource

if TYPE_CHECKING:
    from starlette.applications import Starlette
    from starlette.middleware.base import RequestResponseEndpoint
    from starlette.requests import Request
    from starlette.responses import Response

OAUTH = oauth_resource.ResourceServer.from_env()
HOSTS = os.environ.get("MCP_HOSTS", "").split()
VAULT = vault_notes.Vault(
    Path(os.environ.get("VAULT_MCP_ROOT", "/vault")),
    vault_notes.exclude_paths_from_env(),
)

_allowed = [safe_reads.allowed_hosts_and_origins(host) for host in HOSTS]
mcp = FastMCP(
    "vault",
    transport_security=(
        TransportSecuritySettings(
            allowed_hosts=list(
                dict.fromkeys(h for hosts, _ in _allowed for h in hosts)
            ),
            allowed_origins=[o for _, origins in _allowed for o in origins],
        )
        if HOSTS
        else None
    ),
)


@mcp.tool()
async def search(
    query: str = "", tag: str = "", path: str = "", limit: int = 20
) -> list[dict]:
    """Full-text search of the vault's notes; every word of `query` must appear.

    `tag` keeps notes with that tag (or a nested child tag), `path` keeps notes under that
    folder. Returns each match's path, title and a snippet, best match first.
    """
    return await run_in_threadpool(VAULT.search, query, tag=tag, path=path, limit=limit)


@mcp.tool()
async def read_note(path: str) -> dict:
    """One note's body, frontmatter, tags and outgoing links, by its vault-relative path."""
    return await run_in_threadpool(VAULT.read_note, path)


@mcp.tool()
async def list_folder(path: str = "") -> list[dict]:
    """The folders, notes and other files directly inside a vault folder (root by default)."""
    return await run_in_threadpool(VAULT.list_folder, path)


@mcp.tool()
async def recent_notes(limit: int = 20) -> list[dict]:
    """The most recently modified notes, newest first."""
    return await run_in_threadpool(VAULT.recent_notes, limit)


@mcp.tool()
async def backlinks(path: str) -> list[dict]:
    """The notes that link to the note at `path`."""
    return await run_in_threadpool(VAULT.backlinks, path)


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


def _jwks_health(_request: Request) -> Response:
    if OAUTH.keys.fresh():
        return PlainTextResponse("ok")
    return PlainTextResponse("stale", status_code=503)


def build_app() -> Starlette:
    app = mcp.streamable_http_app()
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
