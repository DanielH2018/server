"""The Cloudflare R2 check for monitor-bridge: free-tier headroom.

Reads config as `cfg.X` and queries R2 through the `src` argument (`bridge.sources.Sources`),
which a test replaces with a fake. Its caches are `src.state.r2_probe` and
`src.state.r2_storage` (`bridge.streaks.State`). Rule and enforcement: bridge/config.py's header.
"""

import json
import time
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from bridge.config import Config
from bridge.sources import Sources
from bridge.parsing import FETCH_BODY_MAX
from bridge.types import JsonValue, as_list, as_object, as_object_list
from verdicts.storage import r2_classify_operations, r2_month_start, r2_usage_verdict


R2_QUERY = """query {
  viewer {
    accounts(filter: {accountTag: %(account)s}) {
      storage: r2StorageAdaptiveGroups(
        limit: 1
        filter: {bucketName: %(bucket)s, datetime_geq: %(storage_since)s}
        orderBy: [datetime_DESC]
      ) {
        max { payloadSize metadataSize uploadCount }
        dimensions { datetime }
      }
      operations: r2OperationsAdaptiveGroups(
        limit: 100
        filter: {bucketName: %(bucket)s, datetime_geq: %(month_start)s}
      ) {
        dimensions { actionType }
        sum { requests }
      }
    }
  }
}"""


def _count(value: JsonValue) -> float:
    """A GraphQL numeric field; null reads as 0, any other non-number raises."""
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RuntimeError(
            "Cloudflare field is %s, not a number" % type(value).__name__
        )
    return value


class R2Usage(NamedTuple):
    """The R2 bucket's usage this month, as `r2_query_usage` reads it."""

    storage_bytes: float | None
    uploads: float
    class_a: float
    class_b: float
    unknown_actions: list[str]


def r2_query_usage(cfg: Config, src: Sources, now: float) -> R2Usage:
    """Read the R2 bucket's usage for the current month.

    One POST for both datasets — same account scope, so splitting it would double the calls and
    the error paths for nothing.
    """
    month_start = r2_month_start(now)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    query = R2_QUERY % {
        "account": json.dumps(cfg.CF_ACCOUNT_ID),
        "bucket": json.dumps(cfg.R2_BUCKET),
        "month_start": json.dumps(month_start.strftime(fmt)),
        # Storage is a point-in-time series, so take the most recent bucket and look back far
        # enough; `datetime` is selected as a dimension because orderBy needs one.
        "storage_since": json.dumps(
            (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=2)).strftime(
                fmt
            )
        ),
    }
    data = as_object(
        src.post_json(
            cfg.CF_GRAPHQL_URL,
            {"query": query},
            headers={"Authorization": "Bearer %s" % cfg.CF_ANALYTICS_TOKEN},
        ),
        "Cloudflare GraphQL response",
    )
    # Cloudflare answers 200 with a populated `errors` on a bad query or under-scoped token;
    # unchecked it would read as a zero-usage bucket.
    errors = data.get("errors")
    if errors:
        raise RuntimeError(
            "Cloudflare GraphQL: %s"
            % "; ".join(
                str(e.get("message", e)) if isinstance(e, dict) else str(e)
                for e in as_list(errors, "Cloudflare GraphQL errors")
            )[:FETCH_BODY_MAX]
        )
    viewer = as_object(
        as_object(data.get("data") or {}, "Cloudflare GraphQL data").get("viewer")
        or {},
        "Cloudflare GraphQL viewer",
    )
    accounts = as_object_list(viewer.get("accounts") or [], "Cloudflare accounts")
    if not accounts:
        raise RuntimeError(
            "Cloudflare GraphQL returned no account for accountTag — wrong CF_ACCOUNT_ID, "
            "or the token is not scoped to this account"
        )
    account = accounts[0]
    storage_rows = as_object_list(account.get("storage") or [], "Cloudflare storage")
    peak = (
        as_object(storage_rows[0].get("max") or {}, "Cloudflare storage max")
        if storage_rows
        else {}
    )
    payload = _count(peak.get("payloadSize"))
    # No row, a null and a 0 are all "no reading", not an empty bucket: Cloudflare answers
    # this way for a bucket that holds objects.
    storage_bytes = payload + _count(peak.get("metadataSize")) if payload else None
    uploads = _count(peak.get("uploadCount"))
    class_a, class_b, unknown = r2_classify_operations(
        as_object_list(account.get("operations") or [], "Cloudflare operations")
    )
    return R2Usage(storage_bytes, uploads, class_a, class_b, unknown)


def check_r2_usage(
    cfg: Config, src: Sources, now: float | None = None
) -> tuple[bool, str]:
    """Throttled R2 free-tier headroom check. (ok, msg).

    An answer with no storage number keeps the last one read (`bridge.streaks.State.r2_storage`)
    and stays up, until R2_STORAGE_UNREAD_MAX_S has passed without one. After a restart there is
    no last number, so the note says storage is not read yet and the same limit applies.

    SUCCESSES are cached for R2_PROBE_INTERVAL_S — month-to-date aggregates do not move on a 300s
    cycle, and Cloudflare's GraphQL API is rate-limited per account. A FAILURE is not cached: these
    calls are free and count against no R2 budget, so unlike b2_reachable there is nothing to
    protect by holding a stale verdict, and a re-probe next cycle detects recovery sooner. The
    one-cycle blip that re-probing would otherwise page on is absorbed by STARTUP_GRACE.
    """
    if not cfg.CF_ACCOUNT_ID or not cfg.CF_ANALYTICS_TOKEN or not cfg.R2_BUCKET:
        return True, "R2 usage check disabled (no account id / token / bucket)"
    now = now if now is not None else time.time()
    if (
        src.state.r2_probe["ts"] is not None
        and src.state.r2_probe["ok"]
        and now - src.state.r2_probe["ts"] < cfg.R2_PROBE_INTERVAL_S
    ):
        return True, "%s (checked %.0fm ago)" % (
            src.state.r2_probe["msg"],
            (now - src.state.r2_probe["ts"]) / 60,
        )
    usage = r2_query_usage(cfg, src, now)
    held = src.state.r2_storage
    uploads = usage.uploads
    unread_s = None
    if usage.storage_bytes is None:
        if held.unread_since is None:
            held.unread_since = now
        unread_s = now - held.unread_since
        uploads = uploads or held.uploads
    else:
        held.storage_bytes, held.uploads = usage.storage_bytes, uploads
        held.unread_since = None
    result = r2_usage_verdict(
        held.storage_bytes,
        uploads,
        usage.class_a,
        usage.class_b,
        usage.unknown_actions,
        cfg.R2_STORAGE_MAX_GB,
        cfg.R2_CLASS_A_MAX,
        cfg.R2_CLASS_B_MAX,
        cfg.R2_UPLOADS_MAX,
        cfg.R2_USAGE_MAX_PCT,
        unread_s,
        cfg.R2_STORAGE_UNREAD_MAX_S,
    )
    src.state.r2_probe["ts"] = now
    src.state.r2_probe["ok"], src.state.r2_probe["msg"] = result
    return result
