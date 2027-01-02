#!/usr/bin/env python3
"""Read-only homelab diagnostics.

One allow-listed surface for the queries that would otherwise be hand-written `curl`/`openssl`
one-offs.

The monitoring stack runs in k3s and publishes no host ports, so a hand-written `curl` needs an
address that outlives a redeploy. This wrapper derives each address at run time, which keeps a
single allow-list entry valid for every subcommand:

    Bash(uv run python scripts/diagnostics/probe.py:*)

It reaches a service by one of three transports:

- The cluster route `<name>.local.<domain>`, pinned to the MetalLB ingress VIP with
  `curl --resolve` (`lib/observability.py:k8s_endpoint`). Prometheus, the homelab Loki
  and Home Assistant go this way. The pin lets a read work while DNS is down.
- The observability Loki's ClusterIP, read from the inventory that pins it
  (`lib/observability.py:observability_loki_ip`). That Loki has no route.
- A k8s Service ClusterIP looked up through kubectl (`probe_lib/cluster_ip.py:
  resolve_service_ip`), for `arr`, whose API path has no Authelia bypass on the route.

Everything it runs is read-only (HTTP GET / TLS handshake / kubectl get).

`--list` prints how to type each subcommand and what it answers.

Exit codes: every verdict subcommand exits 0 or 1 for what it observed, and 75 when it could
not read its source, with the failed read on stderr. `health` exits 3 when the tag names nothing
it can check. The last stdout line is `PROBE-VERDICT: <ok|fail|skip|unreadable> (<detail>)`,
except under `--json` or `--dry-run`.
`lib/exit_codes.py`'s `CONTRACTS` holds the codes, and `--help` renders them.

`metric` and `loki-query` print a formatted view by default (one `<labels> = <value>`
line per series; log lines oldest→newest, each after its UTC time and, when several apps
answer, the app's name; each value of a stepped query after its UTC time) so you don't need to pipe into `python3 -c`
to reshape the JSON — pass `--json` for the raw response.

`ha` is read-only (GET) and authenticates with the SOPS-encrypted claude_ha_token
(server-only — needs the host age key). The token is fed to curl via stdin, never argv.
`arr` works the same way — it pulls `<app>_api_key` from SOPS and passes it via stdin,
so the *arr key never lands in argv / `ps` / shell history. It also REDACTS the
credentials in its own output: `notification`, `downloadclient`, `indexer` and
`importlist` return objects whose `fields[].value` carry a Discord webhook URL, the
qBittorrent password or an indexer API key, and printing them puts a live credential in
the transcript. Pass `--show-secrets` when the value itself is what you need.
Add `--dry-run` to print the command(s) instead of running them.

NB: `cert <public-host>` shows the CLOUDFLARE EDGE cert, NOT Traefik's origin cert — public DNS
resolves the host to Cloudflare, so the TLS handshake terminates there. To inspect the origin
Let's Encrypt cert, point at the origin IP with the host as SNI:
`cert <server-ip>:443 --sni <host>` (origin expiry is also independently watched by
observability's `CertExpiringSoon` rule).
"""

import argparse
import subprocess
import sys

# Use `core.<name>` for anything tests monkeypatch: a `from core import` binds a snapshot the patch
# never reaches.
from diagnostics.probe_lib import core
from lib import observability
from diagnostics.probe_lib.cli_parser import verdict_line
from diagnostics.probe_lib.ha import VERDICT_HA_SUBCOMMANDS
from diagnostics.probe_lib.subcommands import (
    BY_NAME,
    build_parser,
    list_lines,
)

from lib.exit_codes import (
    PROBE_FAILED,
    PROBE_UNREADABLE,
    PROBE_USAGE_ERROR,
)
from lib.kubectl import (
    MissingKubectl,
    WrongCluster,
)


def verdict_path(ns: argparse.Namespace) -> str | None:
    """The subcommand path a `PROBE-VERDICT:` line names for `ns`, or None for no line.

    None for a subcommand that judges nothing, and for `--dry-run` and `--json`, whose stdout
    is a command list or one JSON document that a trailing line would break.
    """
    if ns.dry_run or getattr(ns, "json", False):
        return None
    if ns.cmd == "ha":
        return f"ha {ns.ha_cmd}" if ns.ha_cmd in VERDICT_HA_SUBCOMMANDS else None
    if not BY_NAME[ns.cmd].exits:
        return None
    if ns.cmd == "targets":
        return "targets --pi" if ns.pi else "targets"
    return ns.cmd


def main(argv: list[str] | None = None) -> int:
    """Parse argv, run the matching subcommand, and return its exit code.

    A verdict subcommand's output ends with one `PROBE-VERDICT: <ok|fail|skip|unreadable> (...)`
    line, rendered from the exit code by `cli_parser.verdict_line` so every subcommand
    shares one vocabulary. A source the subcommand could not read raises
    `observability.Unreadable`, which exits `PROBE_UNREADABLE` (75) with the failure on stderr.
    So does a kubectl that is missing, has no readable kubeconfig or serves another cluster, and
    a read that outlasts its timeout.
    An argument it cannot act on raises `core.UsageError`, which exits 64 with no verdict
    line, and any other message-carrying exit is the `fail` verdict.
    The line is printed after the subcommand returns, so `verdict_line` is the only place a
    code becomes a verdict word.
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    ns = parser.parse_args(argv)
    if ns.list:
        print("\n".join(list_lines()))
        return 0
    if ns.cmd is None:
        parser.error("the following arguments are required: cmd")
    subcommand = BY_NAME[ns.cmd]
    if ns.dry_run and not subcommand.dry_run:
        parser.error(f"{ns.cmd} has no --dry-run")
    path = verdict_path(ns)
    try:
        rc = subcommand.run(ns)
    except observability.Unreadable:
        # The exception printed its message to stderr when it was built.
        rc = PROBE_UNREADABLE
    except (WrongCluster, MissingKubectl, subprocess.TimeoutExpired) as exc:
        # An escaping exception exits 1, the `fail` verdict.
        print(f"{ns.cmd}: {exc}", file=sys.stderr)
        rc = PROBE_UNREADABLE
    except core.UsageError:
        # Printed on build, like Unreadable. 64 names no verdict, so no line follows it.
        rc = PROBE_USAGE_ERROR
    except SystemExit as exc:
        # A message-carrying SystemExit is not a failed read: retrying never helps, so it must not
        # exit 75.
        if path is None or isinstance(exc.code, int) or exc.code is None:
            raise
        print(exc.code, file=sys.stderr)
        rc = PROBE_FAILED
    if path:
        # stderr carries the failure, so stdout stays the verdict alone for a caller reading the
        # last line.
        line = verdict_line(path, rc)
        if line:
            print(line)
    return rc


if __name__ == "__main__":
    sys.exit(main())
