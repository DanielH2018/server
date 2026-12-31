"""The Prometheus and Loki query client every caller shares: URL builders, window, transport.

Two callers that cannot share anything else share this. probe.py and postflight.py run on a
host and reach both stores through the VIP-pinned edge with curl (`lib/observability.py`). homelab-mcp runs in a pod built from `python:3.15-slim`, which ships no
curl, and reaches both stores by their in-cluster Service names. Before this module each
built its own query strings and its own Loki window.

STDLIB ONLY, AND NO FIRST-PARTY IMPORT. homelab-mcp's image carries this file flat at
`/app/obs_api.py` (`k8s/roles/homelab-mcp/defaults/main.yml`), where neither `scripts/`
nor any `sys.path` bootstrap exists. A first-party import here breaks that pod at import time,
which no host-side test notices. `test_obs_api.py` imports this file with `scripts/` off
`sys.path` to catch exactly that.

This file is part of homelab-mcp's image build context. homelab-mcp is flux-owned, so a merged
edit here alone moves its content tag, and the next promotion builds the image and rolls the
pod. No separate deploy step applies it.
"""

import json
import urllib.request
from urllib.parse import urlencode

type JsonValue = (
    None | bool | int | float | str | list[JsonValue] | dict[str, JsonValue]
)

# Claude Code reports as `claude-code` from the CLI and the SDK, and as `claude-code-desktop`
# from the desktop app. A selector for the first name alone returns data without the desktop
# sessions.
CLAUDE_CODE_STREAM = '{service_name=~"claude-code.*"}'


def prom_query_url(base: str, promql: str) -> str:
    return f"{base}/api/v1/query?" + urlencode({"query": promql})


def prom_targets_url(base: str) -> str:
    return f"{base}/api/v1/targets"


def loki_labels_url(
    base: str,
    selector: str | None = None,
    start: int | None = None,
    end: int | None = None,
) -> str:
    """The URL that lists the label names of the streams `selector` matches, or of every stream.

    `start` and `end` are nanoseconds since epoch. Unset, Loki picks a window of its own.
    """
    given = {"query": selector, "start": start, "end": end}
    params = {name: value for name, value in given.items() if value is not None}
    url = f"{base}/loki/api/v1/labels"
    return f"{url}?{urlencode(params)}" if params else url


def loki_query_url(
    base: str,
    logql: str,
    limit: int,
    start: int | None = None,
    end: int | None = None,
    direction: str | None = None,
    step: str | int | None = None,
) -> str:
    """Build a Loki `query_range` URL, omitting each optional param when it is unset.

    Args:
        base: The Loki base URL.
        logql: The LogQL query string.
        limit: Max lines to return.
        start: Range start, in nanoseconds since epoch.
        end: Range end, in nanoseconds since epoch.
        direction: `forward` or `backward`.
        step: Evaluation step of a metric query, as Loki parses it (`5m`, or seconds).
            Unset, Loki picks `range / 250`, which a long range makes coarse.
    """
    params = {"query": logql, "limit": limit}
    if start is not None:
        params["start"] = start
    if end is not None:
        params["end"] = end
    if direction is not None:
        params["direction"] = direction
    if step is not None:
        params["step"] = step
    return f"{base}/loki/api/v1/query_range?" + urlencode(params)


def trailing_window_ns(seconds: float, now: float) -> tuple[int, int]:
    """The (start_ns, end_ns) pair for the `seconds` before `now`, as Loki's query_range takes.

    Loki falls back to a ~1h lookback when start/end are omitted, so a query about anything
    older silently returns zero rows, which reads the same as a dead pipeline. Every Loki read
    therefore sends an explicit window built here.

    Raises:
        ValueError: `seconds` is not positive, which would ask for an empty or inverted window.
    """
    if seconds <= 0:
        raise ValueError("the window must be positive")
    return int((now - seconds) * 1e9), int(now * 1e9)


def get_json(url: str, timeout: float = 15.0) -> JsonValue:
    """GET `url` and parse the body as JSON, for a caller that needs no `--resolve` pin.

    The in-cluster transport: a pod resolves Service names itself, so stdlib `urllib` is
    enough. A host caller goes through curl instead (`observability.Client`), because the edge
    route needs the VIP pin that `urllib` cannot express.

    Raises:
        urllib.error.HTTPError: the server answered 4xx/5xx.
        urllib.error.URLError: the request never got an answer.
    """
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.load(resp)
