"""Pure decision core for the fake-remux reconciler (fake_remux_replace.py).

Stdlib-only, no network so it is unit-testable without Sonarr/docker. Split from the I/O shell
exactly like fake_remux_logic.py is split from fake_remux_scan.py.
"""

import os
import re
import sys
from collections.abc import Iterable, Mapping
from typing import Any

# files/ (the install dir on the host): fake_remux_lib's parent.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fake_remux_lib import fake_remux_logic as frl
from fake_remux_lib.fake_remux_ledger import IN_FLIGHT, Ledger, State, move

_WRONG_MAP = re.compile(r"wasn.?t requested", re.I)
_BLOCKED = re.compile(r"blocked till|is disabled|unavailable", re.I)


def matches_any(text: str | None, needles: Iterable[object] | None) -> bool:
    t = (text or "").lower()
    return any(str(n).lower() in t for n in (needles or []))


def _rejections(rel: Mapping[str, Any]) -> list[str]:
    return [str(r) for r in (rel.get("rejections") or [])]


def is_wrong_map(rel: Mapping[str, Any]) -> bool:
    return any(_WRONG_MAP.search(r) for r in _rejections(rel))


def is_blocked_indexer(rel: Mapping[str, Any]) -> bool:
    return any(_BLOCKED.search(r) for r in _rejections(rel))


def in_size_band(rel: Mapping[str, Any], policy: Mapping[str, Any]) -> bool:
    gb = (rel.get("size") or 0) / 1e9
    lo = float(policy.get("min_size_gb", 0))
    hi = float(policy.get("max_size_gb", 1e9))
    return gb == 0 or (lo <= gb <= hi)  # size 0 = unknown → pass


def quality_rank(rel: Mapping[str, Any]) -> int:
    qw = rel.get("qualityWeight")
    return int(qw if qw is not None else (frl.Quality.of(rel).id or 0))


def select_replacement(
    candidates: Iterable[dict[str, Any]] | None, policy: Mapping[str, Any]
) -> tuple[dict[str, Any] | None, str]:
    """Best grabbable candidate, or (None, reason).

    Rejects only what's decidable from the release metadata; authenticity ('actually the claimed
    quality') is enforced post-download by is_authentic. NEVER rejects on codec or resolution —
    quality range is the Sonarr profile's job.
    """
    deny = policy.get("deny_release_groups", [])
    viable = [
        rel
        for rel in (candidates or [])
        if not matches_any(rel.get("title"), deny)
        and not is_wrong_map(rel)
        and not is_blocked_indexer(rel)
        and in_size_band(rel, policy)
    ]
    if not viable:
        return None, "no grabbable clean candidate"
    prefer_g = policy.get("prefer_release_groups", [])
    prefer_ix = policy.get("prefer_indexers", [])
    deprio = policy.get("depreference_codecs", [])

    def key(rel: Mapping[str, Any]) -> tuple[int, ...]:
        """Sort key ranking candidates best-first: tier, non-AV1, CF score, group, indexer, seeders."""
        title = rel.get("title", "")
        return (
            -quality_rank(rel),  # higher tier first
            1 if matches_any(title, deprio) else 0,  # within tier: non-AV1 before AV1
            -(rel.get("customFormatScore") or 0),  # then CF
            0 if matches_any(title, prefer_g) else 1,  # then preferred group
            0 if matches_any(rel.get("indexer"), prefer_ix) else 1,
            -(rel.get("seeders") or 0),  # then seeders
        )

    return sorted(viable, key=key)[0], "selected"


def is_authentic(probe: Mapping[str, Any], policy: Mapping[str, Any]) -> bool:
    """False iff a downloaded file betrays a mislabeled re-encode.

    That is: it claims a stream-copy tier (Remux) but its video stream is a consumer re-encode (a
    re-encoder ENCODER tag or long GOP). A non-remux claim (WEB-DL / Bluray encode) legitimately carries an
    encoder tag → authentic. Codec- and resolution-agnostic — the gate is about honesty, not format.
    """
    quality = probe.get("quality")
    if not frl.is_remux_quality(quality):
        return True
    ev = frl.reencode_evidence(
        quality,
        probe.get("encoder"),
        probe.get("keyframes"),
        int(probe.get("window_s", 40)),
        float(policy.get("gop_max_s", 5)),
        frl.DEFAULT_RE_ENCODER_MARKERS,
    )
    return ev is None


def plan_searches(ledger: Ledger, policy: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return up to searches_per_tick 'detected' entries to interactive-search this tick.

    Oldest first (deterministic), capped so no more than max_concurrent_replacements are in
    flight (grabbed/verifying/importing) at once — a reconciler throttle distinct from the
    detector's MAX_PER_SCAN blast valve. The shell spaces the searches by search_spacing_s and
    never issues a season search. Returns search-action dicts; does not mutate state (the shell
    sets grabbed/held/detected after the grab, so a crash mid-tick simply leaves the entry
    'detected' for the next tick).
    """
    per_tick = int(policy.get("searches_per_tick", 2))
    cap = int(policy.get("max_concurrent_replacements", 5))
    active = sum(1 for r in ledger.values() if r["state"] in IN_FLIGHT)
    slots = cap - active
    if slots <= 0:
        return []
    detected = sorted(
        (r for r in ledger.values() if r["state"] == State.DETECTED),
        key=lambda r: (r.get("firstSeen", 0), r["episodeId"]),
    )
    return [
        {"type": "search", "episodeId": r["episodeId"], "seriesId": r["seriesId"]}
        for r in detected[: min(per_tick, slots)]
    ]


def adopt_in_flight(
    ledger: Ledger, queue_by_episode: Mapping[str, Mapping[str, Any]], now: float
) -> tuple[Ledger, int]:
    """Idempotency guard against a duplicate grab.

    A 'detected' entry whose episode ALREADY has a live download in Sonarr's queue was grabbed on an
    earlier tick whose ledger write never landed — a crash before the save, or a concurrent scan
    clobbering the file. Adopt that in-flight download as 'grabbed' rather than letting
    plan_searches issue a second real grab for it. Safe by construction: the adopted download still
    passes the same post-download authenticity gate before any delete, so adopting an unrelated or
    itself-fake download can never delete the fake prematurely. Returns (ledger, adopted_count); the
    ledger is unchanged when there's nothing to adopt.
    """
    out = dict(ledger)
    adopted = 0
    for ep, rec in ledger.items():
        if rec["state"] != State.DETECTED:
            continue
        item = queue_by_episode.get(str(rec["episodeId"]))
        if item is None:
            continue
        out = move(
            out,
            ep,
            State.GRABBED,
            chosen={
                "guid": None,
                "indexerId": None,
                "title": item.get("title"),
                "quality": frl.Quality.of(item).name,
            },
            lastAction=now,
        )
        adopted += 1
    return out, adopted


def prune_history(ledger: Ledger, retention_days: int, now: float) -> Ledger:
    """Drop 'replaced' entries older than retention_days so the ledger doesn't grow without bound.

    'held' entries are kept — they still page until a human resolves them.
    """
    cutoff = now - int(retention_days) * 86400
    return {
        k: r
        for k, r in ledger.items()
        if not (r["state"] == State.REPLACED and r.get("lastAction", now) < cutoff)
    }


def _apply_verdict(
    out: Ledger,
    ep: str,
    rec: Mapping[str, Any],
    item: Mapping[str, Any] | None,
    probe: Mapping[str, Any],
    policy: Mapping[str, Any],
    now: float,
    actions: list[dict[str, Any]],
) -> Ledger:
    """Shared verify-and-transition for a completed download.

    Authentic -> delete fake + import (-> importing). Else blocklist (if we still have the queue
    item) and retry (-> detected, clearing chosen) or hold at the attempt cap (keeping chosen for
    diagnostics).
    """
    if is_authentic(probe, policy):
        actions.append(
            {
                "type": "delete_file",
                "episodeId": rec["episodeId"],
                "fileId": rec["fakeFileId"],
            }
        )
        actions.append({"type": "import", "episodeId": rec["episodeId"]})
        return move(out, ep, State.IMPORTING, lastAction=now)
    attempts = rec.get("attempts", 0) + 1
    if item is not None:
        actions.append(
            {
                "type": "blocklist",
                "episodeId": rec["episodeId"],
                "queueId": item.get("id"),
            }
        )
    if attempts >= int(policy.get("max_attempts", 3)):
        return move(
            out,
            ep,
            State.HELD,
            attempts=attempts,
            reason="replacement also fake",
            lastAction=now,
        )
    return move(
        out,
        ep,
        State.DETECTED,
        attempts=attempts,
        chosen=None,
        reason="replacement also fake",
        lastAction=now,
    )


def advance(
    ledger: Ledger,
    queue_by_episode: Mapping[str, Mapping[str, Any]],
    files_by_ep: Mapping[str, int | None],
    probes: Mapping[str, Mapping[str, Any]],
    policy: Mapping[str, Any],
    now: float,
) -> tuple[Ledger, list[dict[str, Any]]]:
    """Advance grabbed→verifying→importing→replaced from observed reality.

    Pure: the shell has already grabbed, ffprobed completed downloads (into `probes`, keyed by
    episodeId), and read the queue (`queue_by_episode`, also keyed by episodeId) + current files.
    Emits delete_file / import / blocklist / alert for the shell to execute (only in live mode). No
    delete is ever emitted unless the download is complete AND authentic.
    """
    stall_s = float(policy.get("download_stall_hours", 12)) * 3600
    max_attempts = int(policy.get("max_attempts", 3))
    actions = []
    out = dict(ledger)
    for ep, rec in ledger.items():
        state = rec["state"]
        epk = str(rec["episodeId"])
        if state == State.GRABBED:
            item = queue_by_episode.get(epk)
            if item is None:  # not in the download client's queue
                # Within the grab grace stay grabbed: a new download takes ~30-60s to reach Sonarr's
                # queue.
                if now - rec.get("lastAction", now) < float(
                    policy.get("grab_grace_s", 300)
                ):
                    continue
                cur = files_by_ep.get(epk)
                if cur is not None and cur != rec["fakeFileId"]:
                    # Gone from the queue because Sonarr already imported it: the episode has a new
                    # file, so success.
                    out = move(out, ep, State.REPLACED, lastAction=now)
                    continue
                attempts = rec.get("attempts", 0) + 1
                if attempts >= max_attempts:
                    out = move(
                        out,
                        ep,
                        State.HELD,
                        attempts=attempts,
                        reason="grab lost",
                        lastAction=now,
                    )
                else:
                    out = move(
                        out,
                        ep,
                        State.DETECTED,
                        attempts=attempts,
                        chosen=None,
                        reason="grab lost",
                        lastAction=now,
                    )
                continue
            if item.get("sizeleft", 1) > 0:  # still downloading
                if now - rec.get("lastAction", now) > stall_s:
                    out = move(
                        out, ep, State.HELD, reason="download stalled", lastAction=now
                    )
                continue
            # sizeleft == 0 → fully downloaded → verify (probe supplied by the shell)
            probe = probes.get(epk)
            if probe is None:
                out = move(out, ep, State.VERIFYING, lastAction=now)
                continue
            out = _apply_verdict(out, ep, rec, item, probe, policy, now, actions)
        elif state == State.VERIFYING:
            # re-entrant: same logic as the grabbed→verify branch once a probe arrives
            item = queue_by_episode.get(epk)
            probe = probes.get(epk)
            if probe is None:
                if now - rec.get("lastAction", now) > stall_s:
                    out = move(
                        out,
                        ep,
                        State.HELD,
                        reason="probe unavailable (host ffprobe failed / download path missing)",
                        lastAction=now,
                    )
                continue
            out = _apply_verdict(out, ep, rec, item, probe, policy, now, actions)
        elif state == State.IMPORTING:
            cur = files_by_ep.get(str(rec["episodeId"]))
            if cur is not None and cur != rec["fakeFileId"]:
                out = move(out, ep, State.REPLACED, lastAction=now)
            elif now - rec.get("lastAction", now) > float(
                policy.get("import_timeout_s", 3600)
            ):  # import didn't land within the timeout
                out = move(
                    out,
                    ep,
                    State.HELD,
                    reason="import did not complete",
                    lastAction=now,
                )
    return out, actions
