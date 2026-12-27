"""Helpers shared verbatim between monitor-bridge's check.py and autofix-bridge's autofix.py.

Both bridges are stdlib-only Python loops that read config from the environment and export
each verdict to Prometheus; Alertmanager delivers a firing alert to Discord. They grew as separate files and drifted into their own copies of the
same few pure helpers — this module is the one place those bodies live now.

WHAT MAY LIVE HERE, AND WHY SOME DUPLICATION STAYS
===========================================================
This module is imported by check.py, so bridge/parsing.py's rule binds here too, in a form the
`scripts/diagnostics/tests/probe_cli/test_probe_boundaries.py` precedent widens rather than a strict ban: a helper the test
suites patch directly may still live here, PROVIDED every caller reaches it *qualified* —
`bridge.common.log(...)`, never `from bridge.common import log` — since `monkeypatch.setattr`
rebinds the attribute on this module object, and only a qualified lookup re-reads that attribute
at call time. A from-import binds its own reference at import time and never sees the patch. This
is enforced by `tests/services/monitor_bridge/test_bridge_patch_boundary.py`, which AST-walks every test suite for
`setattr(bridge.common, "X", ...)` and asserts no non-test module reaches `X` via a from-import.
Likewise a helper that reads a module-level constant either suite patches (e.g. `HEARTBEAT_FILE`)
may live here if the constant is taken as an **argument** rather than read as a global — the
caller still defines and patches its own constant, and passes it in at call time, so the existing
`monkeypatch.setattr(check, "HEARTBEAT_FILE", ...)` keeps working. `log` and `touch_heartbeat(path)`
are the two helpers here that rely on this: `log` is qualified everywhere, and `touch_heartbeat`
takes its heartbeat path as an argument instead of reading a module-global.

`_env` and `sanitize` need neither device — they are never patched by either suite, so a plain
from-import is fine and preferred (churn-free; `_env` alone has 145 call sites in check.py).

Everything else on the surface duplication list stays duplicated because unifying it is a
behaviour change, not a patching-boundary problem: `push`, the urllib wrapper
(`_get_json`/`_post_json` vs `_request`), and each file's `main()` sleep loop have genuinely
drifted signatures (`check.push(token, ok, msg)` vs `autofix.push(ok, msg)`) and dozens of direct
patch sites apiece. See bridge/parsing.py's header for the full argument on why a patched name
can't just move without qualification or argument-passing.

ENFORCED by tests/services/monitor_bridge/test_bridge_patch_boundary.py, across both bridges.

Ship path: this file is monitor-bridge's canonical copy. autofix-bridge stages a copy of it onto
the node from here (`role_file('files/bridge/common.py', role='monitor-bridge')`), the
same sibling-copy pattern as `hosts/lib/host_lib.py`, which each host package ships beside its
consumer scripts — never fork a second edited copy under autofix-bridge/files/.
"""

import os
import time
from collections.abc import Iterable

# Pod-side twin of host_lib's `DISCORD_MAX` and `clamp_discord`; the two ship by different
# mechanisms and cannot share a module, so edit both together.
DISCORD_MAX = 1900
DISCORD_TRUNCATED = "\n…(truncated)"


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


# IMPORTING MUST NOT RAISE: `_int` records a bad env value in CONFIG_PROBLEMS and uses the
# default, so cli.py's `main()` prints the list and exits 2 instead of the pod dying at import with
# a traceback naming neither the variable nor its value. cli.py hands the list to `load_config`.
CONFIG_PROBLEMS: list[str] = []


def _int(name: str, default: str) -> int:
    """The `name` env var as an int, recording a malformed value instead of raising.

    Args:
      name: The environment variable to read.
      default: The value used when the variable is unset OR unparseable. A string, so the
        fallback goes through the same parse the env value would.
    """
    raw = _env(name, default)
    try:
        return int(raw)
    except ValueError:
        CONFIG_PROBLEMS.append(
            "%s=%r is not an integer; falling back to %s" % (name, raw, default)
        )
        return int(default)


# A CEILING, not a budget: it only stops a hang. A slow source needs the cheap signal to decide and
# the expensive one only to explain.
HTTP_TIMEOUT = _int("HTTP_TIMEOUT", "10")


def log(*args: object) -> None:
    """Print one log line to stdout.

    It carries NO timestamp of its own. Both bridges run as containers, and the container runtime
    already stamps every line — `kubectl logs --timestamps` prepends the true UTC ingestion time.
    A `time.strftime` stamp with no offset would render the container's local America/Chicago
    wall clock while looking like an ISO instant, and reading it as UTC shifts an event five
    hours. One stamp from the runtime beats two that disagree.

    Callers must reach this qualified as `bridge.common.log(...)`; see this module's header.
    """
    print(*args, flush=True)


def touch_heartbeat(path: str) -> None:
    """Write the current time to `path`, the liveness-probe heartbeat file.

    Takes the path as an argument rather than reading a module-level constant, so each caller's
    own `HEARTBEAT_FILE` (which its test suite patches) still governs where this writes — see
    this module's header.
    """
    try:
        with open(path, "w") as fh:
            fh.write("%s\n" % time.time())
    except OSError as e:  # best-effort like push(); never crash the loop
        log("WARN: heartbeat write failed:", e)


def clamp_discord(content: str, limit: int = DISCORD_MAX) -> str:
    """`content` verbatim when it fits `limit`, else cut so it ENDS in the truncation marker.

    A message over Discord's cap is rejected outright, so an uncapped report is lost rather
    than shortened. The marker tells a reader the message was cut.
    """
    if len(content) <= limit:
        return content
    return content[: limit - len(DISCORD_TRUNCATED)].rstrip() + DISCORD_TRUNCATED


def sanitize(s: object, maxlen: int = 120) -> str:
    """Neutralize adversary-controlled text before it enters a Discord-bound alert msg.

    Release titles, indexer names, n8n workflow names and *arr queue items are
    attacker-influenced — a poisoned indexer/release is the very thing several checks exist to
    catch. autofix-bridge posts its msg straight to a Discord webhook, which renders @mentions
    and markdown, so collapse whitespace, defuse '@' (which forms @everyone/@here/user pings)
    and backticks, and cap the length. monitor-bridge's msg reaches only its log: Alertmanager
    delivers a check's alert to Discord from the gauge's `check` label, never from the msg.
    """
    s = "?" if s is None else str(s)
    s = " ".join(s.split())
    s = s.replace("@", "(at)").replace("`", "'")
    if len(s) > maxlen:
        s = s[: maxlen - 3] + "..."
    return s


# Sonarr applies and releases these import holds itself; matched exactly, so a reason that only
# mentions a TBA title is not one.
SELF_CLEARING_TITLE_HOLDS = (
    "Episode has a TBA title and recently aired",
    "Episode does not have a title and recently aired",
)


def only_title_holds(messages: Iterable[str]) -> bool:
    """Whether `messages` is non-empty and every message is a Sonarr self-clearing title hold.

    Sonarr 4 files such an item as `trackedDownloadState == "importBlocked"`, the state a real
    import refusal also takes, so the messages are the only thing that tells the two apart. A
    blocklist cannot cure the hold: every release of the episode meets the same rule.
    """
    stripped = [m.strip() for m in messages]
    return bool(stripped) and all(m in SELF_CLEARING_TITLE_HOLDS for m in stripped)


def full_records(page: object, what: str) -> list[dict]:
    """The records of an *arr paged reply that holds every record the app has.

    Args:
      page: The parsed reply.
      what: The app and list it came from, such as "Sonarr's queue", for the error message.

    Raises:
      ValueError: The reply is not a page, or it holds fewer records than the app's total.
    """
    records = page.get("records") if isinstance(page, dict) else None
    total = page.get("totalRecords") if isinstance(page, dict) else None
    if not isinstance(records, list) or not isinstance(total, int):
        raise ValueError("%s answered no page of records" % what)
    if total > len(records):
        raise ValueError(
            "%s holds %d records and returned %d" % (what, total, len(records))
        )
    return records
