"""The per-process hysteresis state every check carries across cycles, and the step that advances it.

`State` holds every consecutive-down counter and every throttled-probe cache a check body
mutates. `cli.main()` builds one `Sources` per process, and that `Sources` builds one `State`
as `src.state`, so the state lives exactly as long as the process: a bridge restart resets it,
as it always has. A check body reads it as `src.state.<field>` beside its config and its I/O,
and a test gets a zeroed `State` with every `FakeSources` it builds, so nothing has to clear or
patch a module global between tests (#3866).
"""

from collections.abc import Callable
from dataclasses import dataclass, field
import time
from typing import TypedDict

from bridge.types import CheckResult, JsonValue


class ProbeCache(TypedDict):
    """A throttled probe's last verdict. `ts` None means never probed.

    An explicit sentinel rather than 0.0: "0 seconds since the epoch" is indistinguishable from
    a real timestamp by the cache arithmetic, and only the sheer size of a real time.time()
    keeps that from reading as a fresh cache entry on the first cycle.
    """

    ts: float | None
    ok: bool
    msg: str


class StampedCache(TypedDict):
    """A throttled probe's last verdict, seeded at `ts` 0.0 so the first cycle probes."""

    ts: float
    ok: bool
    msg: str


@dataclass
class R2Storage:
    """The last R2 storage number read, held through answers that carry none.

    `storage_bytes` None means none has been read since the process started. `unread_since` is
    the time of the first answer without a number after the last one that had it.
    """

    storage_bytes: float | None = None
    uploads: float = 0
    unread_since: float | None = None


class B2ProbeCache(TypedDict):
    """The B2 gate's last verdict and how long to hold it.

    `ttl` is chosen per outcome by `checks.b2.check_b2_reachable`: a billed answer from B2 holds
    B2_PROBE_INTERVAL_S, or 0 for a first down one, and a transport failure holds
    B2_TRANSPORT_RETRY_S. It seeds at 0, meaning
    "nothing is cached yet, probe now": the first cycle probes regardless, because `ts` is 0 and
    every real clock is further from it than any interval.
    """

    ts: float
    ok: bool
    msg: str
    ttl: float


class RegistrationCache(TypedDict):
    """The RDAP probe's last outcome and the registration expiry it last read.

    `ts` None means never probed. `expiry` is the Unix time of the registration's expiration
    event, kept through a failed probe, because a registry's answer going missing does not move
    the date it last gave.
    """

    ts: float | None
    ok: bool
    expiry: float | None


def cached_success(
    probe: ProbeCache,
    interval_s: float,
    now: float | None,
    read: Callable[[], CheckResult],
) -> CheckResult:
    """`probe`'s cached success while it is younger than `interval_s`, else `read()`, stored.

    Only a success is served from the cache. A failure is stored but re-read on the next call,
    so a red row clears one cycle after its source is fixed.

    Args:
      probe: The cache to read and update.
      interval_s: How long a success holds, in seconds.
      now: The current Unix time; None reads the clock.
      read: The uncached read. It returns the verdict, a failed fetch included.
    """
    now = now if now is not None else time.time()
    ts = probe["ts"]
    if ts is not None and probe["ok"] and now - ts < interval_s:
        return CheckResult(
            True, "%s (checked %.0fh ago)" % (probe["msg"], (now - ts) / 3600)
        )
    result = read()
    probe["ts"] = now
    probe["ok"], probe["msg"] = result
    return result


def confirmed(state: "State", check: str, ok: bool) -> bool:
    """Whether a throttled check may cache the verdict it just read.

    An up verdict may be cached, and so may a down one that follows another. The first down
    verdict may not, so the next cycle reads the source again before the rule's `for:` ends.
    Without that second read, one refused request would stay down for the whole cache time.

    Args:
      state: Holds the consecutive-down count, which this call advances or resets.
      check: The check's name.
      ok: The verdict just read. Call this once per read, never for a cached verdict.
    """
    count = 0 if ok else state.down_streaks.get(check, 0) + 1
    state.down_streaks[check] = count
    return count != 1


def _never_probed() -> ProbeCache:
    return {"ts": None, "ok": True, "msg": ""}


@dataclass
class State:
    """Every counter and cache a check body carries from one cycle to the next.

    Attributes:
      down_streaks: Consecutive-down count per check name, advanced through `down_streak()` and
        reset to 0 by each check on an `ok` result, or through `confirmed()`.
      n8n_streaks: Per-workflow consecutive-failure streaks (`checks.service.check_n8n`).
      b2_probe: The B2 gate's cache (`checks.b2.check_b2_reachable`).
      b2_storage: When the last completed B2 listing ran and its verdict, or None before the
        first (`checks.b2.check_b2_storage`).
      r2_probe: The R2 usage cache (`checks.r2.check_r2_usage`).
      r2_storage: The storage number that check holds.
      b2_lock_probe: The B2 Object Lock cache (`checks.b2.check_b2_object_lock`).
      r2_lock_probe: The R2 etcd lock canary cache (`checks.r2.check_r2_etcd_lock`).
      email_probe: The SMTP backstop cache (`checks.notify.email_backstop`).
      cloudflare_ips_probe: The Cloudflare allowlist drift cache (`checks.cloudflare_ips`).
      healthchecks_probe: The Healthchecks.io console drift cache (`checks.healthchecks`).
      domain_registration_probe: The RDAP registration-expiry cache
        (`checks.domain_registration`).
      uptime_robot_probe: The Uptime Robot console cache (`checks.uptime_robot`).
      long_mute_posted: Whether the line about the present mute has gone out
        (`checks.notify.check_long_mute`). A restart during a mute posts it a second time.
      etags: `Sources.get_json_cached`'s last `(ETag, body)` per URL.
    """

    down_streaks: dict[str, int] = field(default_factory=dict)
    n8n_streaks: dict = field(default_factory=dict)
    b2_probe: B2ProbeCache = field(
        default_factory=lambda: {
            "ts": 0.0,
            "ok": True,
            "msg": "not yet probed",
            "ttl": 0.0,
        }
    )
    b2_storage: tuple[float, CheckResult] | None = None
    r2_probe: ProbeCache = field(default_factory=_never_probed)
    r2_storage: R2Storage = field(default_factory=R2Storage)
    b2_lock_probe: ProbeCache = field(default_factory=_never_probed)
    r2_lock_probe: ProbeCache = field(default_factory=_never_probed)
    email_probe: StampedCache = field(
        default_factory=lambda: {"ts": 0.0, "ok": True, "msg": "not yet probed"}
    )
    cloudflare_ips_probe: ProbeCache = field(default_factory=_never_probed)
    healthchecks_probe: ProbeCache = field(default_factory=_never_probed)
    uptime_robot_probe: ProbeCache = field(default_factory=_never_probed)
    domain_registration_probe: RegistrationCache = field(
        default_factory=lambda: {"ts": None, "ok": False, "expiry": None}
    )
    long_mute_posted: bool = False
    etags: dict[str, tuple[str, JsonValue]] = field(default_factory=dict)


def down_streak(
    count: int, threshold: float, msg: str, grace_note: str
) -> tuple[int, bool, str]:
    """Pure consecutive-down hysteresis step shared by every per-check grace mechanism.

    Used by check_ha_heartbeat's and check_discord's per-check grace. Call on a DOWN result — the caller resets its own counter to 0 on
    `ok`. Increments `count` and returns (new_count, hold_ok, out_msg): while under
    `threshold` it holds `up` with a "down streak n/N (<grace_note>): msg" note; the
    `threshold`'th straight down pages with "msg (n cycles)".
    """
    count += 1
    if count < threshold:
        return (
            count,
            True,
            "down streak %d/%d (%s): %s" % (count, threshold, grace_note, msg),
        )
    return count, False, "%s (%d cycles)" % (msg, count)
