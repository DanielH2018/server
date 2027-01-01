"""The clock, the config file and the Prometheus answers the poller's test modules share."""

from datetime import UTC, datetime
from pathlib import Path

import claude_triage_poll as poll

T0 = datetime(2026, 10, 15, 18, 30, tzinfo=UTC).timestamp()
HEALTHY = {poll.PROM_AGE_QUERY: [{"value": [T0, "86400"]}]}


def write_config(
    tmp_path: Path,
    mode: str = "armed",
    routes: str = '{"Memory": "triage"}',
) -> str:
    (tmp_path / "state" / "inbox").mkdir(parents=True)
    path = tmp_path / "poll.cfg"
    path.write_text(
        f"STATE_DIR={tmp_path / 'state'}\nPOLL_MODE={mode}\n"
        "PROM_URLS=http://loopback http://cluster-ip\nPOLL_STREAK=1\n"
        f"POLL_ROUTES={routes}\n"
    )
    return str(path)


def reads(*alerts_by_poll, hold: bool = False):
    """A `read` seam answering each poll's `ALERTS` query in turn, with a healthy Prometheus.

    `hold` is whether a deploy hold stands.
    """
    polls = iter(alerts_by_poll)
    answers = {**HEALTHY, poll.HOLD_QUERY: [{"value": [T0, "1"]}] if hold else []}

    def read(base, query, refusal_expected=False):
        return next(polls) if query == poll.ALERTS_QUERY else answers[query]

    return read


def poll_once(config: str, read, started: list[str], *, accept: bool = True) -> int:
    """One poll. `accept` is whether systemd takes the start."""

    def start(episode: str) -> bool:
        started.append(episode)
        return accept

    return poll.main(["claude_triage_poll.py"], config, read, start, lambda: T0)


def falls(*names: str, **labels: str) -> list[dict]:
    return [
        {
            "metric": {"alertname": n, "severity": "critical", **labels},
            "value": [T0, "1"],
        }
        for n in names
    ]
