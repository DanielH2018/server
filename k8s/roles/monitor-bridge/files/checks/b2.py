"""Backblaze B2 checks for monitor-bridge — reachability (the B2_DEPENDENT gate) and storage usage.

Reads config as `cfg.X` and queries B2 through the `src` argument (`bridge.sources.Sources`),
which a test replaces with a fake, so no test patches this module. The probe caches are
`src.state.b2_probe` / `src.state.b2_storage` (`bridge.streaks.State`), so every `Sources`
starts with its own. Rule and enforcement: bridge/config.py's header.
"""

import base64
import time
import urllib.error
import urllib.parse

from bridge.config import Config
from bridge.sources import Sources
from bridge.streaks import confirmed
from bridge.types import (
    CheckResult,
    JsonObject,
    JsonValue,
    as_object,
    as_object_list,
    optional_object,
)
from verdicts.storage import b2_lock_verdict, b2_storage_verdict, b2_sum_versions

# ASSUMPTION, untestable without a live breach: B2 checks the Class B cap before the name lookup, so
# a capped account answers 403, not 404.
B2_CLASS_B_PROBE_FILE = "monitor-bridge-class-b-probe-absent"


def b2_authorize_data(cfg: Config, src: Sources) -> JsonObject:
    """The parsed b2_authorize_account response. Raises on any transport/HTTP failure.

    The bridge's only authorize call, a Class C transaction: `b2_authorize` (the gate) and
    `check_b2_storage` both reach B2 through it.

    DECIDED: the bridge keeps this client rather than using scripts/lib/b2.py's `B2Session`,
    because `check_b2_reachable` picks its cache TTL from the exception type, and
    `lib.b2.http_json` folds a billed HTTP error and an unbilled transport failure into one.
    """
    token = base64.b64encode(
        ("%s:%s" % (cfg.B2_PROBE_KEY_ID, cfg.B2_PROBE_APPLICATION_KEY)).encode()
    ).decode()
    return as_object(
        src.get_json(cfg.B2_PROBE_URL, headers={"Authorization": "Basic %s" % token}),
        "b2_authorize_account response",
    )


def b2_allowed(auth: dict) -> dict:
    """The v4 authorize response's `apiInfo.storageApi.allowed`: buckets, capabilities, prefix."""
    storage = (auth.get("apiInfo") or {}).get("storageApi") or {}
    return storage.get("allowed") or {}


def b2_storage_api(auth: dict) -> tuple[str | None, str | None, str | None]:
    """(api_url, authorization_token, bucket_id) from a v4 authorize response.

    `bucket_id` is the one bucket in `allowed.buckets` when the key is scoped to exactly one,
    which this one is; otherwise there is no bucket to sum and the caller reports that rather
    than guessing.
    """
    storage = (auth.get("apiInfo") or {}).get("storageApi") or {}
    buckets = b2_allowed(auth).get("buckets") or []
    bucket_id = buckets[0].get("id") if len(buckets) == 1 else None
    return storage.get("apiUrl"), auth.get("authorizationToken"), bucket_id


def check_b2_storage(
    cfg: Config, src: Sources, now: float | None = None
) -> tuple[bool, str]:
    """Throttled B2 storage-headroom probe. (ok, msg).

    A completed listing is cached whatever its verdict, because B2 billed it: an up verdict for
    B2_STORAGE_INTERVAL_S, a down one for LOCK_DOWN_RETRY_S once a second listing confirms it
    (`bridge.streaks.confirmed`). So a bucket over the threshold is listed twice, then once an
    hour, and the check can stay down for up to an hour after space is freed.

    A listing that raises is not cached, and the next cycle retries. It is far more likely to be
    a transient 5xx than a cap, which b2_reachable owns, and holding it for an hour would outlast
    the alert's `for: 10m`. Empty credentials -> disabled (stays up).
    """
    if not cfg.B2_PROBE_KEY_ID or not cfg.B2_PROBE_APPLICATION_KEY:
        return True, "B2 storage check disabled (no credentials)"
    now = now if now is not None else time.time()
    if src.state.b2_storage is not None:
        listed_at, held = src.state.b2_storage
        hold = cfg.B2_STORAGE_INTERVAL_S if held.ok else cfg.LOCK_DOWN_RETRY_S
        if now - listed_at < hold:
            return CheckResult(
                held.ok,
                "%s (checked %.0fh ago)" % (held.msg, (now - listed_at) / 3600),
                held.details,
            )
    try:
        api_url, token, bucket_id = b2_storage_api(b2_authorize_data(cfg, src))
        if not api_url or not token:
            raise RuntimeError("B2 auth response carried no storage apiUrl/token")
        if not bucket_id:
            raise RuntimeError(
                "B2 key is not bucket-scoped (no bucketId) — cannot size a bucket"
            )
        pages, truncated = b2_list_versions(cfg, src, api_url, token, bucket_id)
        used, versions = b2_sum_versions(pages)
        result = CheckResult.of(
            b2_storage_verdict(
                used,
                versions,
                truncated,
                cfg.B2_STORAGE_CAP_BYTES,
                cfg.B2_STORAGE_MAX_PCT,
                cfg.B2_STORAGE_MAX_PAGES,
            )
        )
    except Exception as e:
        return CheckResult(False, "B2 storage probe failed: %s" % e, ["probe failed"])
    if confirmed(src.state, "b2_storage", result.ok):
        src.state.b2_storage = (now, result)
    return result


def b2_list_versions(
    cfg: Config, src: Sources, api_url: str, token: str, bucket_id: str
) -> tuple[list[dict], bool]:
    """(pages, truncated) — every b2_list_file_versions page for the bucket.

    Paginates on the (nextFileName, nextFileId) cursor B2 returns; a page with neither is the
    last. Stops at B2_STORAGE_MAX_PAGES and says so, rather than looping on a cursor that never
    clears.
    """
    pages: list[JsonObject] = []
    start_name: JsonValue = None
    start_id: JsonValue = None
    for _ in range(cfg.B2_STORAGE_MAX_PAGES):
        payload: dict[str, JsonValue] = {"bucketId": bucket_id, "maxFileCount": 1000}
        if start_name:
            payload["startFileName"] = start_name
        if start_id:
            payload["startFileId"] = start_id
        page = as_object(
            src.post_json(
                "%s/b2api/v4/b2_list_file_versions" % api_url.rstrip("/"),
                payload,
                headers={"Authorization": token},
            ),
            "b2_list_file_versions response",
        )
        pages.append(page)
        start_name = page.get("nextFileName")
        start_id = page.get("nextFileId")
        if not start_name and not start_id:
            return pages, False
    return pages, True


def b2_authorize(cfg: Config, src: Sources) -> tuple[bool, str]:
    """Authenticate against B2, then spend one Class B call. (ok, msg).

    B2 caps Class B and Class C transactions separately, and `b2_authorize_account` is Class C,
    so authorizing alone reads up while a spent Class B cap fails Longhorn's backup reads. The
    second call is `b2_download_file_by_name` for a name that does not exist
    (`B2_CLASS_B_PROBE_FILE`): B2's 404 `not_found` proves it accepted a Class B call, and a
    cap breach answers 403 `transaction_cap_exceeded` instead.

    Raises:
      urllib.error.HTTPError: B2 answered either call with an error other than that 404, so the
        call was billed. _get_json and _get_bytes append the response body, so a cap breach
        arrives as "HTTP Error 403: ... transaction_cap_exceeded ..." and the check's log line
        carries B2's own cause.
      RuntimeError: Either call never reached B2.
    """
    data = b2_authorize_data(cfg, src)
    # A 200 from something that is not B2 must not read as healthy; either field will do.
    if not (data.get("accountId") or data.get("authorizationToken")):
        return False, "B2 auth returned neither accountId nor authorizationToken"
    api_info = optional_object(data.get("apiInfo"), "apiInfo") or {}
    storage = optional_object(api_info.get("storageApi"), "storageApi") or {}
    download_url = storage.get("downloadUrl")
    buckets = b2_allowed(data).get("buckets") or []
    bucket_name = buckets[0].get("name") if len(buckets) == 1 else None
    if not download_url or not bucket_name:
        return False, (
            "B2 auth carried no downloadUrl/bucketName, so the Class B probe cannot run"
        )
    try:
        src.get_bytes(
            "%s/file/%s/%s"
            % (
                str(download_url).rstrip("/"),
                urllib.parse.quote(str(bucket_name)),
                B2_CLASS_B_PROBE_FILE,
            ),
            headers={"Authorization": str(data.get("authorizationToken") or "")},
        )
    except urllib.error.HTTPError as e:
        if e.code == 404 and "not_found" in str(e.msg):
            return True, "B2 reachable"
        e.msg = "Class B probe: %s" % e.msg
        raise
    return (
        False,
        "B2 Class B probe found %s, which must not exist" % B2_CLASS_B_PROBE_FILE,
    )


def check_b2_reachable(
    cfg: Config, src: Sources, now: float | None = None
) -> tuple[bool, str]:
    """Throttled B2 reachability probe — the gate for the B2_DEPENDENT checks. (ok, msg).

    Empty credentials -> disabled (stays up), like check_n8n's empty API key. Outcomes are cached
    rather than re-probed every cycle: unlike email_backstop, the failure being detected is a
    transaction cap, and retrying would spend more of the budget this check exists to watch. The
    cached verdict is returned (and pushed) every cycle regardless, so the push monitor's heartbeat
    stays alive and the dead-bridge watchdog isn't tripped.

    The cache TTL depends on WHERE the probe failed, because only one of the two shapes costs a B2
    transaction:

      * A response from B2 — success, or an HTTPError such as the 403 carrying
        `transaction_cap_exceeded` — reached the API and was billed. Cached for
        B2_PROBE_INTERVAL_S (30 min), so a cap breach is not re-spent every cycle. The first
        such failure is not cached (`bridge.streaks.confirmed`): the next cycle probes again, so
        one 5xx clears inside the rule's `for: 10m` at the cost of one more billed probe.
      * Anything else (DNS, connect, timeout) never reached B2 and was billed nothing.
        _get_json wraps exactly this class as RuntimeError while re-raising HTTPError untouched,
        which is what makes the two separable here. Cached for B2_TRANSPORT_RETRY_S (one cycle).

    Without that split, one transient failure pins the gate DOWN for the full 30 minutes: when
    the bridge's first cycle after a restart probes B2 before cluster egress is serving,
    `B2 Reachable` reads DOWN long after the outage ends — the cache holds back the RECOVERY,
    not just the retry. Re-probing a connection that never landed is free, so
    there is nothing to protect there.

    The cache is `src.state.b2_probe`, reset on container restart like the streak counters.
    """
    if not cfg.B2_PROBE_KEY_ID or not cfg.B2_PROBE_APPLICATION_KEY:
        return True, "B2 reachability check disabled (no credentials)"
    now = now if now is not None else time.time()
    if now - src.state.b2_probe["ts"] < src.state.b2_probe["ttl"]:
        return src.state.b2_probe["ok"], "%s (checked %.0fm ago)" % (
            src.state.b2_probe["msg"],
            (now - src.state.b2_probe["ts"]) / 60,
        )
    try:
        ok, msg = b2_authorize(cfg, src)
        ttl = cfg.B2_PROBE_INTERVAL_S
    except urllib.error.HTTPError as e:
        # B2 answered, so the call was billed — hold the full interval.
        ok, msg, ttl = False, "B2 unreachable: %s" % e, cfg.B2_PROBE_INTERVAL_S
    except Exception as e:
        # Never reached B2, so nothing was billed — retry on the next cycle.
        ok, msg, ttl = False, "B2 unreachable: %s" % e, cfg.B2_TRANSPORT_RETRY_S
    if not confirmed(src.state, "b2_reachable", ok):
        ttl = 0
    src.state.b2_probe["ts"] = now
    src.state.b2_probe["ok"] = ok
    src.state.b2_probe["msg"] = msg
    src.state.b2_probe["ttl"] = ttl
    return ok, msg


def check_b2_object_lock(
    cfg: Config, src: Sources, now: float | None = None
) -> tuple[bool, str]:
    """Daily read of the Object Lock setting on the bucket the B2 key is scoped to. (ok, msg).

    Every answer from B2 is cached, a refusal included, because each probe costs two Class C
    calls: an up verdict for B2_LOCK_PROBE_INTERVAL_S, a down one for LOCK_DOWN_RETRY_S, so a
    lock the operator fixes clears within the hour. A first down verdict is not cached, so the
    next cycle confirms it (`bridge.streaks.confirmed`). A transport failure was billed nothing,
    so it raises and the next cycle probes again. Empty credentials disable the check.
    """
    if not cfg.B2_PROBE_KEY_ID or not cfg.B2_PROBE_APPLICATION_KEY:
        return True, "B2 Object Lock check disabled (no credentials)"
    now = now if now is not None else time.time()
    cache = src.state.b2_lock_probe
    hold = cfg.B2_LOCK_PROBE_INTERVAL_S if cache["ok"] else cfg.LOCK_DOWN_RETRY_S
    if cache["ts"] is not None and now - cache["ts"] < hold:
        return cache["ok"], "%s (checked %.0fh ago)" % (
            cache["msg"],
            (now - cache["ts"]) / 3600,
        )
    try:
        auth = b2_authorize_data(cfg, src)
        api_url, token, bucket_id = b2_storage_api(auth)
        if not api_url or not token or not bucket_id:
            raise RuntimeError(
                "B2 auth response carried no storage apiUrl, token or bucketId"
            )
        granted = b2_allowed(auth).get("capabilities")
        capabilities = (
            [c for c in granted if isinstance(c, str)]
            if isinstance(granted, list)
            else []
        )
        listed = as_object(
            src.post_json(
                "%s/b2api/v4/b2_list_buckets" % api_url.rstrip("/"),
                {"accountId": auth.get("accountId"), "bucketId": bucket_id},
                headers={"Authorization": token},
            ),
            "b2_list_buckets response",
        )
        buckets = as_object_list(listed.get("buckets") or [], "b2_list_buckets buckets")
        if buckets:
            result = CheckResult.of(b2_lock_verdict(buckets[0], capabilities))
        else:
            result = CheckResult(
                False, "B2 lists no bucket with the key's bucketId", ["bucket missing"]
            )
    except urllib.error.HTTPError as e:
        result = CheckResult(
            False, "B2 refused the Object Lock read: %s" % e, ["read refused"]
        )
    if confirmed(src.state, "b2_object_lock", result.ok):
        cache["ts"] = now
        cache["ok"], cache["msg"] = result
    return result
