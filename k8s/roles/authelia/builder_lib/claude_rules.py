"""The access_control rules that narrow Claude's Authelia accounts below a service's tier."""

from lib.container_entry import gated
from renderer.builders.role import Context

# DECIDED: Claude's accounts read the apps on the LAN names and change nothing in them (operator,
# 2026-12-28). Authelia matches a WebSocket upgrade as a GET, so an app that writes over a socket
# is `closed`.
WRITE_METHODS = ["POST", "PUT", "PATCH", "DELETE"]


def claude_rules(ctx: Context, networks: list[str]) -> list[dict[str, str | list[str]]]:
    """The rules for Claude's accounts, in first-match order, from each `claude_access`.

    They belong ahead of the per-tier rules, because Authelia takes the first match. First each
    level refuses the accounts it leaves out, then each `post_reads` passes. One rule at the end
    refuses every write on every `.local` name to every account, so an entry without the key is
    `read_only`. The levels are:

    - `closed`: no account opens the app.
    - `tests_only`: the UI tests' account reads it.
    - `operator_sessions`: the UI tests' account reads it, and so do the sessions that run as the
      operator. The UNIX user `claude` does not open it.
    - `read_only`: every account reads it.

    `post_reads` lists path patterns the app reads with POST. Authelia matches each against the
    path and its query string.

    Args:
        ctx: The role's render context.
        networks: The sources a `post_reads` rule admits, the same list the tiers use.

    Returns:
        Rule mappings in first-match order, sorted by host, so a reorder of the services does
        not roll Authelia.

    Raises:
        ValueError: `claude_access` on an entry that is not gated, or `post_reads` on a
            `closed` one, where it would change nothing.
    """
    tests = f"user:{ctx['authelia_k8s_claude_user']}"
    agent = f"user:{ctx['authelia_k8s_agent_user']}"
    unix = f"user:{ctx['authelia_k8s_claude_unix_user']}"
    accounts = [agent, unix, tests]
    readers: dict[str, list[str]] = {
        "closed": [],
        "tests_only": [tests],
        "operator_sessions": [agent, tests],
        "read_only": accounts,
    }
    hosts: dict[str, list[str]] = {level: [] for level in readers}
    scoped: list[dict[str, str | list[str]]] = []
    for entry in sorted(ctx["services"], key=lambda item: item["name"]):
        access = entry.get("claude_access")
        if access is None:
            continue
        name, level = entry["name"], access["level"]
        if not gated(entry):
            raise ValueError(f"{name!r} declares claude_access but is not gated")
        post_reads = access.get("post_reads")
        if level == "closed" and post_reads:
            raise ValueError(f"{name!r} is closed, so its post_reads change nothing")
        host = f"{entry['hostname']}.local.{ctx['domain']}"
        hosts[level].append(host)
        if post_reads:
            one_factor = entry["auth_tier"] == "one_factor"
            scoped.append(
                {
                    "domain": host,
                    "policy": entry["auth_tier"],
                    "subject": readers[level] if one_factor else [tests],
                    "networks": networks,
                    "methods": ["POST"],
                    "resources": post_reads,
                }
            )
    refused: list[dict[str, str | list[str]]] = [
        {
            "domain": sorted(hosts[level]),
            "policy": "deny",
            "subject": [account for account in accounts if account not in admitted],
        }
        for level, admitted in readers.items()
        if hosts[level] and admitted != accounts
    ]
    return [
        *refused,
        *scoped,
        {
            "domain": f"*.local.{ctx['domain']}",
            "policy": "deny",
            "subject": accounts,
            "methods": WRITE_METHODS,
        },
    ]
