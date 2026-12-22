"""Guards and writes for the deploy UI. A guard returns None to allow, else the refusal text.

`land.sh` meets `DEPLOY_HOLD` on its own: it refuses a forward-only pin bump before the merge,
and any other landing merges and ends `promote-held`. So no guard here reads the hold.
"""

import hmac
import os
import signal
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path


REQUIRED_HEADER = "X-Deploy-UI"
# k8s/roles/traefik/templates/config/livesync-gate.yml.j2 sets it on the page's route.
KEY_HEADER = "X-Deploy-UI-Key"
PROXY_KEY = "deploy_ui_proxy_key"


def write_allowed(
    headers: Mapping[str, str], credentials_dir: Path | None
) -> str | None:
    """Refuse a write without the CSRF-style header, a JSON body or the route's key.

    `credentials_dir` is systemd's credential directory, which holds the key as `PROXY_KEY`.
    Every write is refused while the key is missing or empty.
    """
    h = {k.lower(): v for k, v in headers.items()}
    if h.get(REQUIRED_HEADER.lower()) != "1":
        return f"missing {REQUIRED_HEADER}: 1 header"
    if not h.get("content-type", "").startswith("application/json"):
        return "body must be application/json"
    try:
        key = (credentials_dir or Path("/-")).joinpath(PROXY_KEY).read_bytes().strip()
    except OSError:
        key = b""
    if not key:
        return (
            f"the route key is not loaded: the operator stores `{PROXY_KEY}` "
            "and runs `host_secrets.py sync daniel-box`"
        )
    if not hmac.compare_digest(h.get(KEY_HEADER.lower(), "").encode(), key):
        return "the request did not come through the page's route"
    return None


def guard_cancel(pid: int, listed: set[int]) -> str | None:
    """Refuse to cancel a pid the in-flight panel didn't list."""
    if pid not in listed:
        return f"pid {pid} is not a listed landing"
    return None


def terminate(pid: int) -> None:
    """SIGTERM the children first, then the pid.

    Not killpg: a landing started from a shell shares that shell's group, and killing the
    group takes the operator's session.
    """
    kids = subprocess.run(
        ["pgrep", "-P", str(pid)],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    ).stdout.split()
    for k in kids + [str(pid)]:
        try:
            os.kill(int(k), signal.SIGTERM)
        except ProcessLookupError:
            pass


def audit(line: str) -> None:
    """Write one logfmt line to stderr, which the unit's journal keeps as `deploy-ui`.

    Alloy ships it to Loki beside the Landings board.
    """
    print(line, file=sys.stderr, flush=True)
