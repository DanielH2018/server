"""Shared plumbing for probe's subcommands: Home Assistant, secrets, redaction, durations.

The Prometheus and Loki client is `lib/observability.py`, beside the URL builders in
`lib/obs_api.py`. A handler that reads it takes a `client` argument defaulting to
`observability.CLIENT`, and a test passes a `Client(fetch=...)` fake instead of patching.
That injected object is the seam to give a new reader ("I/O behind one injectable object" in
`docs/repo/python-code-organization.md`).

Every domain module imports this one as ``core`` and calls through the module
(``core.sops_extract(...)``) rather than binding the names locally. Some tests still
monkeypatch these helpers, and a name bound into another module's globals by
``from core import sops_extract`` would not see the patch;
`scripts/diagnostics/tests/probe_cli/test_probe_boundaries.py` refuses one.
"""

import argparse
import getpass
import os
import re
import shlex
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlencode
from zoneinfo import ZoneInfo

import sys as _sys

from lib import estate, observability, prom_duration, secret_store
from lib.obs_api import loki_query_url, prom_query_url
from lib.prom_duration import UNIT_SECONDS
from lib.exit_codes import PROBE_USAGE_ERROR
from lib.repo_paths import SECRETS
from lib.ssh import ssh_argv


# Local time: the operator reads these windows next to `journalctl`.
_CHICAGO = ZoneInfo("America/Chicago")

# The window Loki reads when a query names no start.
_LOKI_DEFAULT_WINDOW_S = 3600


def ha_host() -> str:
    """HA's unsuffixed .local hostname.

    Carries no Authelia and pointed at the same HA before AND after the cutover. Since
    the bridge teardown (slice-7 BT4) the name serves from the cluster edge, and
    host-shell DNS for it rides the Cloudflare grey-cloud wildcard — so callers pin it
    to the ingress VIP (ha_resolve) instead of trusting DNS.
    """
    return f"home-assistant.local.{estate.domain()}"


def ha_resolve() -> str:
    """A curl --resolve pin for ha_host(), aimed at the MetalLB ingress VIP.

    Same reason as k8s_endpoint: the host shell's answer for the name is not the cluster edge.
    """
    return f"{ha_host()}:443:{estate.metallb_vip()}"


def ha_base() -> str:
    return f"https://{ha_host()}"


def longhorn_b2_bucket() -> str:
    """The B2 bucket Longhorn's `default` BackupTarget writes to, read from inventory.

    The bucket name grants nothing without the B2 key pair, so reading it needs no age key.
    """
    return estate.group_var("k3s_longhorn_b2_bucket")


# A Claude Code query against the wrong store returns an empty result that looks like a lost
# stream.
LOKI_STORES = ("homelab", "observability")
LOKI_STORE_HELP = (
    "which Loki to ask: `homelab` (loki-homelab: pod, syslog and monitor-bridge logs) or "
    "`observability` (Claude Code OTEL — every stream whose `service_name` starts with "
    "`claude-code` lives there and nowhere else)"
)

# The value has to start with `claude-code`: loki-homelab has its own `service_name` label, so a
# pattern such as `.+` does not name a store.
_CLAUDE_CODE_SELECTOR_RE = re.compile(r'service_name\s*=~?\s*"claude-code')


def pick_loki_store(logql: str, requested: str | None) -> tuple[str, str | None]:
    """(store, note) for a LogQL query: which Loki answers it, and a stderr line saying so.

    Pure. `requested` is the `--loki` value, None when unset. Only the claude-code selector
    is judged: it has exactly one home, and asking the other store returns a well-formed
    empty result rather than an error. Unset, that selector routes to observability
    with a note; every other query keeps the homelab default with no note.

    Raises:
        UsageError: `--loki homelab` was asked for explicitly with the claude-code selector.
    """
    claude_code = bool(_CLAUDE_CODE_SELECTOR_RE.search(logql))
    if requested is None:
        if claude_code:
            return "observability", (
                "loki-query: the `claude-code` services live only in observability's Loki; "
                "asking that store (pass --loki to choose)."
            )
        return "homelab", None
    if requested == "homelab" and claude_code:
        raise UsageError(
            "loki-query: the `claude-code` services are observability's streams, and "
            "--loki homelab names the store that never holds them. An empty answer here "
            "means nothing. Re-run with --loki observability, or use `otelq logs '<logql>'`."
        )
    return requested, None


def age_phrase(seconds: float) -> str:
    """`"45 min"` under two hours, `"7h"` above it. A negative age reads as zero."""
    seconds = max(0.0, seconds)
    if seconds < 2 * 3600:
        return f"{int(seconds // 60)} min"
    return f"{int(seconds // 3600)}h"


def parse_duration_seconds(text: str) -> float:
    """`30m` / `6h` / `2d` / `1w` -> seconds. Raises UsageError on anything else.

    Loki's default query window is an hour, which silently hides anything older — a backup run
    75 minutes ago simply returns nothing, and an empty result reads as "no backups" rather than
    "you did not ask far enough back".
    """
    m = re.fullmatch(r"(\d+)([mhdw])", text.strip())
    if not m:
        raise UsageError(f"bad duration {text!r} — use forms like 30m, 6h, 2d, 1w")
    return int(m.group(1)) * UNIT_SECONDS[m.group(2)]


def _window_edge_s(text: str, now: float) -> float:
    """A `--since`/`--until` value as an epoch: an ISO date or time, else a duration before `now`.

    An ISO value with no offset is UTC.
    """
    try:
        at = datetime.fromisoformat(text.strip())
    except ValueError:
        return now - parse_duration_seconds(text)
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).timestamp()


def since_window_ns(
    since: str | None, until: str | None = None
) -> tuple[int | None, int | None]:
    """`--since`/`--until` -> the (start_ns, end_ns) pair Loki's query_range takes.

    Each is a duration before now, or an ISO date or time: `--since 8d --until 3d` is the
    window from 8 days ago to 3 days ago, and `--since 2026-12-22 --until 2026-12-23` is one
    fixed UTC day. (None, None) when neither is set. `--until` alone leaves the start to Loki,
    which reads an hour back from the end.
    """
    if not since and not until:
        return None, None
    now = datetime.now(_CHICAGO).timestamp()
    end_s = _window_edge_s(until, now) if until else now
    if not since:
        return None, int(end_s * 1e9)
    start_s = _window_edge_s(since, now)
    if start_s >= end_s:
        raise UsageError(
            f"--since {since} must reach further back than --until {until}"
        )
    return int(start_s * 1e9), int(end_s * 1e9)


def searched_window_ns(since: str | None, until: str | None) -> tuple[int, int]:
    """The (start_ns, end_ns) a log query reads, with Loki's own default where a flag is unset."""
    start, end = since_window_ns(since, until)
    if end is None:
        end = int(datetime.now(_CHICAGO).timestamp() * 1e9)
    return end - int(_LOKI_DEFAULT_WINDOW_S * 1e9) if start is None else start, end


def step_covers_window(step: str | None, start: int | None, end: int | None) -> bool:
    """Whether one `step` spans the whole window, given as `since_window_ns` returns it.

    False for an unset step, and for one this cannot read, which Loki then judges.
    """
    if not step:
        return False
    step_s = float(step) if step.isdecimal() else prom_duration.seconds(step)
    if step_s is None:
        return False
    if start is None or end is None:
        return step_s >= _LOKI_DEFAULT_WINDOW_S
    # The nanoseconds came through a float, so two windows of one length differ by a few hundred.
    return step_s >= round((end - start) / 1e9, 3)


def loki_request_url(base: str, ns: argparse.Namespace) -> str:
    """The URL that answers the parsed `loki-query` arguments `ns` on the Loki at `base`.

    A metric query whose step covers the window is one instant query at the window's end. Loki
    moves both ends of a stepped query out to a multiple of the step, so it would answer with
    several values, none of them the window's own. A log query always takes `query_range`,
    because Loki refuses one as an instant query.
    """
    start, end = since_window_ns(ns.since, ns.until)
    is_log_query = ns.logql.lstrip("( \t\n").startswith("{")
    if is_log_query or not step_covers_window(ns.step, start, end):
        return loki_query_url(
            base, ns.logql, ns.limit, start=start, end=end, step=ns.step
        )
    url = prom_query_url(f"{base}/loki", ns.logql)
    return url if end is None else f"{url}&{urlencode({'time': end})}"


def print_dry_run(url: str, resolve: str | None = None) -> int:
    """Print the plain curl argv for --dry-run and return 0.

    The shape shared by every subcommand whose dry run is just "show the one GET this
    would make".
    """
    print(" ".join(observability.curl_argv(url, resolve=resolve)))
    return 0


class UsageError(SystemExit):
    """An argument the probe cannot act on, such as `--since 3x`.

    It exits `PROBE_USAGE_ERROR` (64) rather than 75, because a retry of the same invocation can
    never succeed, and rather than 1, because the probe observed nothing. Like
    `observability.Unreadable`, it prints its message to stderr when it is built.

    Attributes:
        message: what was wrong with the argument, and the forms that are accepted.
    """

    def __init__(self, message: str) -> None:
        self.message = message
        print(message, file=_sys.stderr)
        super().__init__(PROBE_USAGE_ERROR)

    def __str__(self) -> str:
        return self.message


def get_status(
    url: str,
    config_body: str | None = None,
    timeout: float = observability.DEFAULT_TIMEOUT,
    resolve: str | None = None,
    host: str | None = None,
) -> tuple[int, str]:
    """GET `url`, returning (http_status, body) instead of raising.

    For a caller that judges the status itself, such as postflight, which reports a 401 as a
    stale credential rather than a crash. `config_body` is a full `curl --config` body (e.g.
    `header = "X-Api-Key: ..."`) fed via stdin, so credentials stay out of argv. `resolve` is
    a curl --resolve pin (k8s_endpoint's second element). `host` runs curl on that host over
    ssh, as `config_get` does. Status 0 means curl itself failed: connection refused, DNS, a
    timeout, or an ssh that did not connect.
    """
    argv = observability.curl_argv(url, timeout=timeout, resolve=resolve)
    argv[-1:-1] = ["-o", "-", "-w", "\n%{http_code}"]
    if config_body:
        argv[-1:-1] = ["--config", "-"]
    if host:
        argv = ssh_argv(host, shlex.join(argv))
    # `--max-time` bounds the transfer; the subprocess timeout backstops a curl that never starts
    # (wedged DNS, stalled TLS).
    try:
        out = subprocess.run(
            argv,
            input=config_body or "",
            capture_output=True,
            text=True,
            timeout=timeout + 5,
        )
    except subprocess.TimeoutExpired:
        return 0, f"curl did not return within {timeout + 5}s"
    if out.returncode != 0:
        return 0, out.stderr.strip()
    body, _, code = out.stdout.rpartition("\n")
    if code and not code.isdigit():
        # `-w` always appends digits, so output without them is not curl's; read it as a failed
        # transfer.
        return 0, f"curl output ended in {code[:80]!r}, not an HTTP status"
    return int(code or 0), body


def k8s_namespace() -> str:
    """The workload namespace, read from inventory (plaintext, not a secret)."""
    return estate.group_var("k8s_namespace")


_AGE_KEY_ENV = (
    "SOPS_AGE_KEY",
    "SOPS_AGE_KEY_FILE",
    "SOPS_AGE_KEY_CMD",
    "SOPS_AGE_SSH_PRIVATE_KEY_FILE",
)


def holds_age_key() -> bool:
    """Whether this user gives sops any age identity: an env source, or the default keys.txt."""
    if any(os.environ.get(name) for name in _AGE_KEY_ENV):
        return True
    config = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.isfile(os.path.join(config, "sops", "age", "keys.txt"))


def sops_extract(key_name: str, secrets_dir: Path = SECRETS) -> str:
    """Decrypt one secret from its file.

    Requires an age key, which the operator holds and the `claude` agent user does not.
    """
    path = secret_store.value_file(key_name, secrets_dir)
    key = secret_store.value_key(key_name, secrets_dir)
    out = subprocess.run(
        ["sops", "-d", "--extract", f'["{key}"]', str(path)],
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        if not holds_age_key():
            raise observability.Unreadable(
                f"could not decrypt {key_name}: user {getpass.getuser()} holds no age key, "
                f"so it cannot read {path}. Ask the operator to run this subcommand; "
                "see docs/claude/sessions/claude-agent-user.md#what-the-claude-user-cannot-do. "
                f"sops said: {out.stderr.strip()}"
            )
        raise observability.Unreadable(
            f"could not decrypt {key_name} from {path}: {out.stderr.strip()}"
        )
    return out.stdout.strip()


# Redact only the token: `docs/platform.md` queries `|= "_handle_signal_show_view"`.
# `{32,}` is a floor, not the token's length.
_LOG_SECRET_RE = re.compile(r"(refresh_token[\"']?:\s*[\"']?)[0-9a-f]{32,}")

# Torznab failures log Prowlarr's `apikey=`; no separator is required because `--json` filters a raw
# body where `&` may be `\u0026`.
_APIKEY_RE = re.compile(r"(apikey=)[^&#;\s\"'\\]+", re.IGNORECASE)

# Covers older records the Alloy stages did not strip; each class stops at a JSON string's end for
# `--json`.
_LOG_TOKEN_RES = (
    re.compile(r"(discord(?:app)?\.com/api/webhooks/[0-9]+/)[A-Za-z0-9_-]{20,}"),
    re.compile(r"(/api/webhook/)[0-9A-Za-z_-]{16,}"),
)

REDACTED = "<redacted>"

SECRET_NAME_PARTS = (
    "apikey",
    "password",
    "passkey",
    "webhook",
    "token",
    "secret",
    "credential",
    "cookie",
    "auth",
)

# Matched whole, not as substrings, so `sortKey=date` still prints; `code` is an OAuth authorization
# code.
_SECRET_NAMES = frozenset({"key", "rsskey", "pass", "torrentpass", "code", "jwt"})

# A URL query parameter inside any text: `?apikey=…`, `&token=…`, or the JSON-escaped
# `\u0026token=…`. The value stops at a quote or a backslash so a match inside a raw JSON body
# never runs past the end of its string, and at a `?` so a nested URL's own query is read too.
_QUERY_PARAM_RE = re.compile(r"([?&;]|u0026)([^=&#?;\s\"'\\]+)=([^&#;?\s\"'\\]*)")

# `%3F`/`%26`/`%3B` separate and `%3D` assigns, in either hex case; the value stops at the next
# encoded separator or `%23`.
_ENCODED_QUERY_PARAM_RE = re.compile(
    r"(%3F|%26|%3B)([^=&#?;%\s\"'\\]+)(%3D)((?:(?!%26|%3B|%23)[^&#;\s\"'\\])*)",
    re.IGNORECASE,
)

# The whole query goes under these two paths, in a request line, a full URL and a percent-encoded
# one. The path may not continue a longer one (`/api/rest/…`).
_WHOLE_QUERY_RES = (
    re.compile(
        r"((?:(?<![A-Za-z0-9_.~%-])|https?://[^/\s\"?]+)/(?:rest|share/img)/[^\"?\s]*\?)"
        r"(?!(?:<|\\u003c)redacted)(?:[^\"\\\s]|\\.)+"
    ),
    re.compile(
        r"(%3A%2F%2F[^%\s\"]+%2F(?:rest|share%2Fimg)%2F(?:(?!%3F)[^\"&\s])*%3F)[^\"&\s\\]+",
        re.IGNORECASE,
    ),
)


# A private tracker puts the passkey in the path, before or after `/announce`. A magnet link holds
# the same URL percent-encoded.
_ANNOUNCE_KEY_RES = (
    re.compile(r"(/|%2F)[0-9A-Z_-]{16,}(?=(?:/|%2F)announce)", re.IGNORECASE),
    re.compile(r"((?:/|%2F)announce(?:\.php)?(?:/|%2F))[0-9A-Z_-]{16,}", re.IGNORECASE),
)


def name_is_secret(name: object) -> bool:
    """True when a URL query parameter, JSON key or field name reads as credential-bearing."""
    low = unquote(str(name)).lower().replace("_", "").replace("-", "")
    return low in _SECRET_NAMES or any(part in low for part in SECRET_NAME_PARTS)


def redact_url_secrets(text: str) -> str:
    """Return `text` with each URL's credentials replaced.

    They are the values of credential-named query parameters and a tracker's passkey beside
    `/announce`. The URL around them (host, path, the other parameters) still prints.
    """

    def _sub(m: re.Match[str]) -> str:
        if m.group(3) and name_is_secret(m.group(2)):
            return f"{m.group(1)}{m.group(2)}={REDACTED}"
        return m.group(0)

    def _encoded_sub(m: re.Match[str]) -> str:
        if m.group(4) and name_is_secret(m.group(2)):
            return f"{m.group(1)}{m.group(2)}{m.group(3)}{REDACTED}"
        return m.group(0)

    for pattern in (*_WHOLE_QUERY_RES, *_ANNOUNCE_KEY_RES):
        text = pattern.sub(rf"\g<1>{REDACTED}", text)
    text = _QUERY_PARAM_RE.sub(_sub, text)
    return _ENCODED_QUERY_PARAM_RE.sub(_encoded_sub, text)


def redact_log_secrets(text: str) -> str:
    """Return `text` with credential values that pods log replaced by `<redacted>`.

    Pure, so a test asserts what reaches stdout without stubbing the HTTP call. Operates on raw
    text rather than a parsed body, because `/api/error_log` is a plain-text log, not JSON.
    """
    text = _LOG_SECRET_RE.sub(rf"\g<1>{REDACTED}", text)
    text = _APIKEY_RE.sub(rf"\g<1>{REDACTED}", text)
    for pattern in _LOG_TOKEN_RES:
        text = pattern.sub(rf"\g<1>{REDACTED}", text)
    return redact_url_secrets(text)


def _rows_from_loki(data: dict) -> list[tuple[int, str]]:
    """Flatten a Loki query_range response into a time-sorted list of rows.

    Each row is an (ns_ts, line) tuple, across all returned streams.
    """
    rows = [
        (int(ts), line)
        for stream in (data.get("data") or {}).get("result") or []
        for ts, line in stream.get("values") or []
    ]
    rows.sort()
    return rows


def ha_curl_argv(
    url: str, timeout: float = observability.DEFAULT_TIMEOUT, resolve: str | None = None
) -> list[str]:
    """curl argv for an HA GET.

    The bearer header is fed via stdin (`--config -`, see ha_curl_config), so the token NEVER
    appears in argv / `ps` / shell history.
    """
    argv = ["curl", "-sS", "--max-time", str(timeout), "--config", "-"]
    if resolve:
        argv += ["--resolve", resolve]
    return argv + [url]


def config_get(
    url: str,
    config_body: str,
    resolve: str | None = None,
    host: str | None = None,
    timeout: float = observability.DEFAULT_TIMEOUT,
) -> str:
    """Authenticated GET whose auth header is fed via curl `--config -` stdin (never argv).

    `host` runs curl on that host over ssh instead of locally. The header still travels on
    stdin, so it reaches neither host's argv. `timeout` is curl's `--max-time` in seconds.

    Returns the response body.

    Raises:
        observability.Unreadable: curl or ssh exited non-zero.
    """
    argv = ha_curl_argv(url, timeout=timeout, resolve=resolve)
    if host:
        argv = ssh_argv(host, shlex.join(argv))
    out = subprocess.run(
        argv,
        input=config_body,
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        raise observability.Unreadable(f"curl {url} failed: {out.stderr.strip()}")
    return out.stdout
