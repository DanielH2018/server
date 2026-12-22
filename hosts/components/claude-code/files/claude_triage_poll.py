#!/usr/bin/env python3
"""Find monitors that just went down and start one triage run per episode, as the agent user.

`claude-triage-poll.timer` runs this every two minutes. It reads two Prometheus vectors, the firing
`ALERTS` and Prometheus's own start time. It keeps per-key state in
`<STATE_DIR>/poll-state.json` and opens an episode only on an up→down transition that has held
for `POLL_STREAK` polls. A key that stays down keeps one episode until it recovers.

Three modes, from `POLL_MODE` in the root-owned config:

- `off`: read nothing and change nothing.
- `shadow`: log each episode it would queue, and append it to `<STATE_DIR>/shadow.jsonl`.
- `armed`: queue the episode in the inbox, and start the oldest queued episode whenever no
  run holds the runner's lock.

`POLL_ROUTES` is a JSON object that maps an alert name, or `<alert>:<service>`, to the profile
that runs its episode; the service key wins, and the profile `none` opens nothing. A fall the
table does not route opens no run. The poller logs it as skipped, and in shadow mode appends it
to `shadow.jsonl` with `"skipped": "unrouted"`, so the week of records the operator reads before
arming shows what the table dropped. An unreadable table routes nothing.

In every mode but `off`, each poll writes `<STATE_DIR>/homelab_triage_unrouted.prom`, a counter of
the falls the table has no key for, per alert and service, kept in the state file. A fall the
table routes to `none`, or that a restartable service holds back, is not counted. The unit's
`publish-textfile` line copies the file to node_exporter, and `backprop.py triage` reads it.

Each such poll also writes `<STATE_DIR>/homelab_triage_undiagnosed.prom`, the number of newest runs
in a row that ended without a diagnosis. It is published the same way, and the alert
`ClaudeTriageNotDiagnosing` reads it. A drill counts like any other run, so one that ends in a
diagnosis resets the number to 0.

`RESTART_SERVICES` is a JSON list of the services on the restart broker's allowlist. A fall of
one is unrouted whatever the table says, so a restart cannot open the next episode.

The first poll after a state file is created is a baseline. It records what is already firing
and starts nothing, so arming never fires on every known alert at once.

A failed read leaves every key as it was. The alert keys also stay as they were for
`ALERTS_SETTLE_S` after Prometheus starts, because a restarted Prometheus fires nothing until
each rule's `for:` delay, or the grace period of a restored one, has passed again. Any other
key that is not firing recovers, including a key that an earlier version of this poller stored
for a source it has since dropped: the first successful poll drops it and opens no episode,
because no source can recover it any more.
"""

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

sys.path.append("/usr/lib/homelab")
from host_lib import WARNING, atomic_write, log, parse_env_file, write_textfile
from prom_envelope import PromAnswerError, prom_result
from weekly_window import in_weekly_window

CONFIG = "/etc/claude-triage/config.env"
# Watchdog always fires by design; shadow and drill alerts page nobody.
ALERTS_QUERY = (
    'ALERTS{alertstate="firing", alertname!="Watchdog", shadow!="true", drill!="true"}'
)
PROM_AGE_QUERY = 'time() - process_start_time_seconds{job="prometheus"}'
# Rules with `for:` up to 10m refire within it; longer ones return after Prometheus's 10-minute
# grace period.
ALERTS_SETTLE_S = 1200
HOLD_ALERT = "DeployHoldActive"
EPISODE_MAX = 63
# The POLL_ROUTES profile that opens nothing.
NO_PROFILE = "none"
# The `service` a workload alert carries when workload-service.yaml cannot name its role.
UNMAPPED = "unmapped"
# The prefix on every journal line, as `log` writes it.
TAG = "claude-triage-poll"
UNROUTED_METRIC = "homelab_triage_unrouted_falls_total"
UNROUTED_FILE = "homelab_triage_unrouted.prom"
UNDIAGNOSED_METRIC = "homelab_triage_undiagnosed_runs"
UNDIAGNOSED_FILE = "homelab_triage_undiagnosed.prom"
# The one state in claude_triage_run.py's STATES that means the run found a cause.
DIAGNOSED = "diagnosed"


def prom_vector(
    base_url: str,
    query: str,
    timeout: float = 10,
    urlopen: Callable = urllib.request.urlopen,
    *,
    refusal_expected: bool = False,
) -> list[dict] | None:
    """The `result` list of an instant query, or None when the read failed.

    A failure is logged at warning priority with the URL and the cause. `read_all` falls back
    to the next URL, so without the line a dead loopback Prometheus left no trace while the
    ClusterIP answered. With `refusal_expected`, a refused connection logs at no priority
    instead, so `journalctl -p warning` stays clear of it: it is how loopback answers on the
    node Prometheus does not run on, and `read_all` sets it only for a URL with a fallback
    behind it. `urlopen` is the seam a test replaces.
    """
    url = f"{base_url.rstrip('/')}/api/v1/query?" + urllib.parse.urlencode(
        {"query": query}
    )
    try:
        with urlopen(url, timeout=timeout) as resp:
            body = json.load(resp)
    except (OSError, ValueError) as exc:
        # urllib wraps the socket's ConnectionRefusedError in a URLError's `reason`.
        if refusal_expected and isinstance(
            getattr(exc, "reason", exc), ConnectionRefusedError
        ):
            log(
                "Prometheus refused the connection; trying the next URL",
                tag=TAG,
                url=base_url,
                query=query,
            )
            return None
        log(
            f"Prometheus read failed: {exc}",
            WARNING,
            tag=TAG,
            url=base_url,
            query=query,
        )
        return None
    try:
        return prom_result(body)
    except PromAnswerError as exc:
        log(
            f"Prometheus answered without a result: {exc}",
            WARNING,
            tag=TAG,
            url=base_url,
            query=query,
        )
        return None


def read_all(
    urls: list[str], read: Callable[..., list[dict] | None]
) -> dict[str, list[dict]] | None:
    """Every query from the first URL that answers them all, or None when none does.

    Prometheus publishes loopback only on the node it runs on, so the pinned ClusterIP after
    it reaches Prometheus from either node. `read` takes `refusal_expected`, true for every
    URL but the last, so the expected refusal on the other node is not logged as a warning.
    """
    queries = {
        "alerts": ALERTS_QUERY,
        "prom_age": PROM_AGE_QUERY,
    }
    for i, base in enumerate(urls):
        found = {}
        for name, query in queries.items():
            result = read(base, query, refusal_expected=i < len(urls) - 1)
            if result is None:
                break
            found[name] = result
        else:
            return found
    return None


def value(series: dict) -> float:
    return float(series.get("value", [0, "nan"])[1])


def unknown_sources(found: dict[str, list[dict]]) -> set[str]:
    """The key prefixes whose emptiness this poll does not prove recovered."""
    unknown = set()
    ages = [value(s) for s in found["prom_age"]]
    if not ages or min(ages) < ALERTS_SETTLE_S:
        unknown.add("alert")
    return unknown


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def down_keys(alerts: list[dict]) -> dict[str, dict]:
    """Every alert firing now, keyed `alert:<name>:<service>`."""
    found: dict[str, dict] = {}
    for series in alerts:
        m = series.get("metric", {})
        name = m.get("alertname", "")
        if not name or name == HOLD_ALERT:
            continue
        service = m.get("service", "")
        found[f"alert:{name}:{service}"] = {
            "source": "alertmanager",
            "monitor": name,
            "service": service,
            "severity": m.get("severity", ""),
        }
    return found


def episode_id(key: str, now: float) -> str:
    """`<yyyymmddThhmm>-<slug>`, held to the runner's EPISODE_ID shape."""
    stamp = time.strftime("%Y%m%dt%H%M", time.gmtime(now))
    body = slug(key.replace(":", " ")) or "episode"
    return f"{stamp}-{body}"[:EPISODE_MAX].rstrip("-")


def parse_routes(text: str) -> dict[str, str]:
    """POLL_ROUTES as a dict; anything but a JSON object of strings routes nothing."""
    try:
        routes = json.loads(text)
    except ValueError:
        routes = None
    if not isinstance(routes, dict) or not all(
        isinstance(v, str) for v in routes.values()
    ):
        log(f"POLL_ROUTES is not a JSON object of profiles: {text!r}", WARNING, tag=TAG)
        return {}
    return routes


def parse_services(cfg: dict[str, str]) -> frozenset[str]:
    """The services RESTART_SERVICES lists.

    Raises:
        ValueError: the key is missing or is not a JSON list of strings. The poll fails rather
            than route a restartable service, which an empty set would do.
    """
    text = cfg.get("RESTART_SERVICES")
    try:
        services = json.loads(text or "")
    except ValueError:
        services = None
    if not isinstance(services, list) or not all(isinstance(s, str) for s in services):
        raise ValueError(f"RESTART_SERVICES is not a JSON list of services: {text!r}")
    return frozenset(services)


def route(
    entry: dict, routes: dict[str, str], restartable: frozenset[str] = frozenset()
) -> str | None:
    """The profile a down key's fall opens, or None when nothing routes it.

    A service in `restartable` is on the restart broker's allowlist, and no fall of it opens
    an episode, whatever the table says: a restart must not be able to open the next episode.
    While any service is restartable, a fall with the service `unmapped` opens nothing either.
    A workload alert carries that label while its mapping series is missing, so the fall may
    be a restarted workload's.
    """
    monitor = entry.get("monitor", "")
    service = entry.get("service", "")
    if restart_guarded(service, restartable):
        return None
    profile = routes.get(f"{monitor}:{service}", routes.get(monitor))
    return None if profile == NO_PROFILE else profile


def restart_guarded(service: str, restartable: frozenset[str]) -> bool:
    return service in restartable or (bool(restartable) and service == UNMAPPED)


def unlisted(entry: dict, routes: dict[str, str], restartable: frozenset[str]) -> bool:
    """True when the table has no key for the fall and no restartable service holds it back."""
    monitor, service = entry.get("monitor", ""), entry.get("service", "")
    return (
        f"{monitor}:{service}" not in routes
        and monitor not in routes
        and not restart_guarded(service, restartable)
    )


def _label(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def unrouted_textfile(counts: dict[str, int]) -> str:
    """The counter file for `counts`, which `step` keys `<alertname>\\t<service>`."""
    lines = [
        f"# HELP {UNROUTED_METRIC} Alert falls that POLL_ROUTES has no key for.",
        f"# TYPE {UNROUTED_METRIC} counter",
    ]
    for key, n in sorted(counts.items()):
        alert, _, service = key.partition("\t")
        lines.append(
            f'{UNROUTED_METRIC}{{alertname="{_label(alert)}",service="{_label(service)}"}} {n}'
        )
    return "\n".join(lines) + "\n"


def _diagnosed(record: Path) -> bool:
    """Whether the run record at `record` holds a diagnosis; False when it cannot be read."""
    try:
        run = json.loads(record.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return False
    return isinstance(run, dict) and run.get("state") == DIAGNOSED


def undiagnosed_runs(runs_dir: Path) -> int:
    """How many of the newest records under `runs_dir`, in a row, hold no diagnosis."""
    records = sorted(
        runs_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    return next((n for n, r in enumerate(records) if _diagnosed(r)), len(records))


def undiagnosed_textfile(count: int) -> str:
    """The gauge file for `count` runs in a row."""
    return (
        f"# HELP {UNDIAGNOSED_METRIC} Newest triage runs in a row without a diagnosis.\n"
        f"# TYPE {UNDIAGNOSED_METRIC} gauge\n"
        f"{UNDIAGNOSED_METRIC} {count}\n"
    )


def in_reboot_window(cfg: dict[str, str], now: float) -> bool:
    """The weekly reboot, from the mute's lead before it to the grace after it."""
    try:
        weekday = int(cfg["REBOOT_WEEKDAY"])  # cron numbering: 0 is Sunday
        start_min = int(cfg["REBOOT_HOUR"]) * 60 + int(cfg["REBOOT_MINUTE"])
        before = int(cfg.get("REBOOT_BEFORE_MIN", "10"))
        after = int(cfg.get("REBOOT_GRACE_MIN", "30"))
    except KeyError, ValueError:
        return False
    return in_weekly_window(now, weekday, start_min, before, after)


def step(
    state: dict,
    down: dict[str, dict] | None,
    hold: bool,
    muted: bool,
    now: float,
    streak_needed: int,
    storm_size: int,
    routes: dict[str, str],
    unknown: set[str] | frozenset[str] = frozenset(),
    restartable: frozenset[str] = frozenset(),
) -> tuple[dict, list[dict]]:
    """Advance the per-key state by one poll; return (new state, episodes to open).

    `down` is None when the read failed, and `unknown` names the sources (`alert`) whose keys
    this poll cannot judge: either way those keys keep their state. The baseline waits for a
    poll that can judge every source, so a source that comes back later cannot read its
    standing alerts as new falls. A key recovers when it stops firing.

    A fall that `routes` does not route comes back as a `skipped` record rather than an
    episode, and still opens its key, so it is reported once per fall. Skipped falls never
    count towards a storm. Each episode carries its `profile`, and a storm is per profile.
    A skipped fall the table has no key for (`unlisted`) also adds one to the state's
    `unrouted` count for its `<alertname>\t<service>`.
    """
    if down is None:
        return state, []
    baseline = not state.get("baseline")
    if baseline and unknown:
        return state, []
    keys = dict(state.get("keys", {}))
    ready: list[str] = []
    for key in down:
        if key.split(":", 1)[0] in unknown:
            continue
        entry = dict(keys.get(key, {}))
        if baseline:
            entry.update(streak=streak_needed, open=True, since=now)
        elif not entry.get("open"):
            entry["streak"] = entry.get("streak", 0) + 1
            if entry["streak"] >= streak_needed:
                ready.append(key)
        keys[key] = entry
    for key in list(keys):
        if key in down or key.split(":", 1)[0] in unknown:
            continue
        del keys[key]  # recovered: the next fall is a new episode
    episodes: list[dict] = []
    unrouted = dict(state.get("unrouted", {}))
    if ready and not (hold or muted):
        by_profile: dict[str, list[str]] = {}
        for k in sorted(ready):
            profile = route(down[k], routes, restartable)
            if profile is None:
                episodes.append(
                    {"id": episode_id(k, now), "skipped": "unrouted", **down[k]}
                )
                if unlisted(down[k], routes, restartable):
                    label = (
                        f"{down[k].get('monitor', '')}\t{down[k].get('service', '')}"
                    )
                    unrouted[label] = unrouted.get(label, 0) + 1
            else:
                by_profile.setdefault(profile, []).append(k)
        for profile, runs in sorted(by_profile.items()):
            if len(runs) > storm_size:
                episodes.append(
                    {
                        "id": episode_id(f"storm {profile}", now),
                        "profile": profile,
                        "storm": True,
                        "down": [down[k] for k in runs],
                    }
                )
            else:
                episodes += [
                    {"id": episode_id(k, now), "profile": profile, **down[k]}
                    for k in runs
                ]
        for key in ready:
            keys[key].update(open=True, since=now)
    # While held or muted, a ready key keeps its streak and opens once the gate lifts.
    return {**state, "baseline": True, "keys": keys, "unrouted": unrouted}, episodes


def lock_free(path: str) -> bool:
    """True when no run holds the runner's `flock`; probing takes and drops it at once."""
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    finally:
        os.close(fd)
    return True


def queued(inbox: str) -> list[str]:
    """Episode ids waiting in the inbox, oldest first."""
    try:
        names = [n for n in os.listdir(inbox) if n.endswith(".json")]
    except OSError:
        return []
    names.sort(key=lambda n: (os.path.getmtime(os.path.join(inbox, n)), n))
    return [n[: -len(".json")] for n in names]


def start_run(episode: str) -> None:
    unit = f"claude-triage@{episode}.service"
    rc = subprocess.run(
        ["systemctl", "start", "--no-block", unit], check=False
    ).returncode
    if rc != 0:
        log(f"could not start {unit} (exit {rc})", WARNING, tag=TAG)


def drain(state: dict, state_dir: str, start: Callable[[str], None]) -> dict:
    """Start the oldest queued episode when no run holds the lock; return the new state.

    The runner deletes an episode's inbox file when it finishes, so a file this poller already
    started that is still queued once the lock is free belongs to a run that crashed. That run
    paged through OnFailure=; starting it again would crash and page on every poll.
    """
    inbox = os.path.join(state_dir, "inbox")
    waiting = queued(inbox)
    started = [e for e in state.get("started", []) if e in waiting]
    pending = [e for e in waiting if e not in started]
    if pending and lock_free(os.path.join(state_dir, "run.lock")):
        log(f"starting {pending[0]}", tag=TAG)
        start(pending[0])
        started.append(pending[0])
    return {**state, "started": started}


def main(
    argv: list[str],
    config_path: str = CONFIG,
    read: Callable[..., list[dict] | None] = prom_vector,
    start: Callable[[str], None] = start_run,
    now: Callable[[], float] = time.time,
) -> int:
    """One poll; `read`, `start` and `now` are the seams a test replaces."""
    argparse.ArgumentParser(
        prog="claude_triage_poll.py",
        description="Poll Prometheus's ALERTS once and start triage for new episodes.",
    ).parse_args(argv[1:])
    cfg = parse_env_file(config_path)
    mode = cfg.get("POLL_MODE", "off")
    if mode == "off":
        return 0
    state_dir = cfg["STATE_DIR"]
    state_path = os.path.join(state_dir, "poll-state.json")
    try:
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
    except OSError, ValueError:
        state = {}
    t = now()
    urls = cfg.get("PROM_URLS", "http://127.0.0.1:9090").split()
    found = read_all(urls, read)
    if found is None:
        log(
            f"no Prometheus answered every query; tried {' '.join(urls)}",
            WARNING,
            tag=TAG,
        )
        down, hold, unknown = None, False, set()
    else:
        down = down_keys(found["alerts"])
        hold = any(
            a.get("metric", {}).get("alertname") == HOLD_ALERT for a in found["alerts"]
        )
        unknown = unknown_sources(found)
    state, episodes = step(
        state,
        down,
        hold,
        in_reboot_window(cfg, t),
        t,
        int(cfg.get("POLL_STREAK", "2")),
        int(cfg.get("POLL_STORM_SIZE", "3")),
        parse_routes(cfg.get("POLL_ROUTES", "{}")),
        unknown,
        parse_services(cfg),
    )
    for episode in episodes:
        detail = json.dumps(episode, sort_keys=True)
        if episode.get("skipped"):
            log(f"skipped {episode['id']}, not in POLL_ROUTES: {detail}", tag=TAG)
        elif mode == "armed":
            path = os.path.join(state_dir, "inbox", f"{episode['id']}.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(episode, f, indent=2, sort_keys=True)
            log(f"queued {episode['id']}", tag=TAG)
        else:
            log(f"shadow: would queue {episode['id']}: {detail}", tag=TAG)
        if mode != "armed":
            with open(
                os.path.join(state_dir, "shadow.jsonl"), "a", encoding="utf-8"
            ) as f:
                f.write(json.dumps({"at": t, **episode}, sort_keys=True) + "\n")
    if mode == "armed":
        state = drain(state, state_dir, start)
    write_textfile(
        os.path.join(state_dir, UNROUTED_FILE),
        unrouted_textfile(state.get("unrouted", {})),
        0o640,
    )
    write_textfile(
        os.path.join(state_dir, UNDIAGNOSED_FILE),
        undiagnosed_textfile(undiagnosed_runs(Path(state_dir, "runs"))),
        0o640,
    )
    atomic_write(state_path, json.dumps(state, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
