"""The access_control rules that narrow Claude's two Authelia accounts below a service's tier."""

from lib.container_entry import gated
from renderer.builders.role import Context

# DECIDED: Claude's accounts read these apps and change nothing in them (operator, 2026-12-22).
# Authelia matches a WebSocket upgrade as a GET, so an app that writes over a socket is `closed`.
WRITE_METHODS = ["POST", "PUT", "PATCH", "DELETE"]


def claude_rules(ctx: Context, networks: list[str]) -> list[dict[str, str | list[str]]]:
    """One rule per level, and one per path exception, from each entry's `claude_access`.

    They belong ahead of the per-tier rules, because Authelia takes the first match. An entry
    without the key keeps its tier for both accounts. The levels are:

    - `closed`: neither account opens the app.
    - `tests_only`: the UI tests' account reads it and the agent's does not open it.
    - `read_only`: both read it.

    `post_reads` lists path patterns the app reads with POST. `closed_paths` lists path patterns
    neither account may request. Authelia matches both against the path and its query string.

    Args:
        ctx: The role's render context.
        networks: The sources a `post_reads` rule admits, the same list the tiers use.

    Returns:
        Rule mappings in first-match order, sorted by host, so a reorder of the services does
        not roll Authelia.

    Raises:
        ValueError: `claude_access` on an entry that is not gated, or a path list on a
            `closed` one, where it would change nothing.
    """
    agent = f"user:{ctx['authelia_k8s_agent_user']}"
    tests = f"user:{ctx['authelia_k8s_claude_user']}"
    both = [agent, tests]
    hosts: dict[str, list[str]] = {"closed": [], "tests_only": [], "read_only": []}
    scoped: list[dict[str, str | list[str]]] = []
    for entry in sorted(ctx["services"], key=lambda item: item["name"]):
        access = entry.get("claude_access")
        if access is None:
            continue
        name, level = entry["name"], access["level"]
        if not gated(entry):
            raise ValueError(f"{name!r} declares claude_access but is not gated")
        closed_paths = access.get("closed_paths")
        post_reads = access.get("post_reads")
        if level == "closed" and (closed_paths or post_reads):
            raise ValueError(f"{name!r} is closed, so its path lists change nothing")
        host = f"{entry['hostname']}.local.{ctx['domain']}"
        hosts[level].append(host)
        if closed_paths:
            scoped.append(
                {
                    "domain": host,
                    "policy": "deny",
                    "subject": both,
                    "resources": closed_paths,
                }
            )
        if post_reads:
            agent_reads = level == "read_only" and entry["auth_tier"] == "one_factor"
            scoped.append(
                {
                    "domain": host,
                    "policy": entry["auth_tier"],
                    "subject": both if agent_reads else [tests],
                    "networks": networks,
                    "methods": ["POST"],
                    "resources": post_reads,
                }
            )
    readable = sorted(hosts["tests_only"] + hosts["read_only"])
    rules: list[dict[str, str | list[str]]] = [
        {"domain": sorted(hosts["closed"]), "policy": "deny", "subject": both},
        {"domain": sorted(hosts["tests_only"]), "policy": "deny", "subject": [agent]},
        *scoped,
        {
            "domain": readable,
            "policy": "deny",
            "subject": both,
            "methods": WRITE_METHODS,
        },
    ]
    return [rule for rule in rules if rule["domain"]]
