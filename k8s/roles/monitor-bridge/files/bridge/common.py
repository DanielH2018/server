"""The helpers every other module may import: the env readers, `log`, `touch_heartbeat`, `sanitize`.

It imports no module of this role, so `bridge/config.py` and `bridge/net.py` can both import it.
"""

import os
import time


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

    It carries NO timestamp of its own. The container runtime already stamps every line — `kubectl logs --timestamps` prepends the true UTC ingestion time.
    A `time.strftime` stamp with no offset would render the container's local America/Chicago
    wall clock while looking like an ISO instant, and reading it as UTC shifts an event five
    hours. One stamp from the runtime beats two that disagree.
    """
    print(*args, flush=True)


def touch_heartbeat(path: str) -> None:
    """Write the current time to `path`, the liveness-probe heartbeat file.

    Takes the path as an argument, so each caller's own `HEARTBEAT_FILE` governs where this
    writes.
    """
    try:
        with open(path, "w") as fh:
            fh.write("%s\n" % time.time())
    except OSError as e:  # best-effort like push(); never crash the loop
        log("WARN: heartbeat write failed:", e)


def sanitize(s: object, maxlen: int = 120) -> str:
    """Make a name another service chose safe to put in an alert.

    A check's `details` become `homelab_check_detail` labels, which the rule summaries print to
    Discord. Discord renders @mentions and markdown, so collapse whitespace, defuse '@' (which
    forms @everyone/@here/user pings) and backticks, and cap the length.
    """
    s = "?" if s is None else str(s)
    s = " ".join(s.split())
    s = s.replace("@", "(at)").replace("`", "'")
    if len(s) > maxlen:
        s = s[: maxlen - 3] + "..."
    return s
