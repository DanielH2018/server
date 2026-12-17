"""Alertmanager's silences and inhibitions, which Prometheus' `ALERTS` series cannot show.

Two readers: `probe.py health <tag>` names the silence or inhibition on a gated alert, and
`probe.py monitors` lists the active silences and the alerts `ALERTS` lacks. Both read through Alertmanager's GET-only LAN
door (`k8s/roles/observability/builder_lib/metrics.py:alertmanager_read_route`),
which admits `/api/v2/alerts` and `/api/v2/silences` alone. The design is answer 2 of
docs/archive/monitoring/alertmanager-ui-and-readers.md.

Neither read decides a verdict. A silence mutes a page, not a deploy's health, so a silenced
alert still fails the gate; an unread Alertmanager prints a line saying so.
"""

from collections.abc import Callable, Mapping, Sequence
from urllib.parse import urlencode

# `probe_lib` is a namespace package under `scripts/`, as in health_alerts.py.
import sys as _sys


# `core.<name>` for anything the tests monkeypatch.
from lib import observability
from lib.exit_codes import PROBE_UNREADABLE
from lib.json_types import JsonValue, as_list, as_object


def endpoint() -> tuple[str, str | None]:
    """(base_url, curl --resolve pin) for the read door."""
    return observability.k8s_endpoint("alertmanager")


def alerts_url(base: str, tag: str) -> str:
    """Every alert Alertmanager holds for `tag`, silenced and inhibited ones included."""
    return f"{base}/api/v2/alerts?" + urlencode({"filter": f'service="{tag}"'})


def active_alerts_url(base: str) -> str:
    """Every active alert Alertmanager holds, silenced and inhibited ones included."""
    return f"{base}/api/v2/alerts?" + urlencode({"active": "true"})


def silences_url(base: str) -> str:
    return f"{base}/api/v2/silences"


def read(
    url: str, pin: str | None, fetch: Callable[..., JsonValue] | None = None
) -> list[JsonValue]:
    """The JSON list Alertmanager answers at `url`.

    Raises:
        observability.Unreadable: curl failed, or the body is not a JSON list (a Traefik 404 page when
            the door is not deployed).
    """
    data = (fetch or observability.CLIENT.parsed)(url, resolve=pin)
    if not isinstance(data, list):
        raise observability.Unreadable(
            f"Alertmanager answered {url} with {str(data)[:300]}"
        )
    return data


def service_alerts(tag: str) -> list[JsonValue]:
    """Alertmanager's alerts for `tag`, read through the door."""
    base, pin = endpoint()
    return read(alerts_url(base, tag), pin)


def is_gated(labels: Mapping[str, JsonValue]) -> bool:
    """Whether an alert with `labels` is in C7's gated set, as `gated_selectors` selects it."""
    return (
        labels.get("shadow") != "true"
        and labels.get("alertname") != "Watchdog"
        and (labels.get("severity") == "critical" or labels.get("verify") == "true")
    )


def suppression_lines(alerts: Sequence[JsonValue]) -> list[str]:
    """One line per gated alert in `alerts` that a silence or an inhibition mutes. Pure."""
    lines = []
    for raw_alert in alerts:
        alert = as_object(raw_alert, "alert")
        labels = as_object(alert.get("labels") or {}, "alert labels")
        status = as_object(alert.get("status") or {}, "alert status")
        if not is_gated(labels):
            continue
        name = (
            f"{labels.get('alertname', '?')}{{severity={labels.get('severity', '?')}}}"
        )
        for field, how in (
            ("silencedBy", "silenced by"),
            ("inhibitedBy", "inhibited by"),
        ):
            ids = status.get(field)
            if ids:
                lines.append(
                    f"  alertmanager: {name} {how} {', '.join(map(str, as_list(ids, field)))}; "
                    "a muted page still fails this gate"
                )
    return sorted(lines)


def gate_notes(
    tag: str, alerts: Callable[[str], Sequence[JsonValue]] = service_alerts
) -> list[str]:
    """`suppression_lines` for `tag`, or one note saying Alertmanager went unread.

    `alerts` is the read, which a test replaces.
    """
    try:
        return suppression_lines(alerts(tag))
    except observability.Unreadable as exc:
        return [
            f"  note: Alertmanager unread, so silences and inhibitions are unknown: {exc}"
        ]


# (isEqual, isRegex) to the matcher operator, as Alertmanager's own UI prints it.
_OPS = {
    (True, False): "=",
    (True, True): "=~",
    (False, False): "!=",
    (False, True): "!~",
}


def _matcher(m: Mapping[str, JsonValue]) -> str:
    op = _OPS[(bool(m.get("isEqual", True)), bool(m.get("isRegex")))]
    return f'{m.get("name", "?")}{op}"{m.get("value", "")}"'


def format_silences(silences: Sequence[JsonValue] | str) -> tuple[list[str], int]:
    """(lines, exit code) for the active silences in `silences`, one line each. Pure.

    `silences` is the parsed `/api/v2/silences` list, or a string saying why it went unread.
    Expired and pending silences are left out. A silence is not a problem, so the code is 0
    unless the read failed, which is PROBE_UNREADABLE.
    """
    if isinstance(silences, str):
        return [f"  alertmanager silences unread: {silences}"], PROBE_UNREADABLE
    lines = []
    for raw_silence in silences:
        s = as_object(raw_silence, "silence")
        if as_object(s.get("status") or {}, "silence status").get("state") != "active":
            continue
        matchers = ",".join(
            _matcher(as_object(m, "silence matcher"))
            for m in as_list(s.get("matchers") or [], "silence matchers")
        )
        lines.append(
            f"  {s.get('id', '?')} {{{matchers}}} until {s.get('endsAt', '?')} "
            f"by {s.get('createdBy', '?')}: {s.get('comment', '')}"
        )
    return sorted(lines), 0


def read_silences() -> list[JsonValue]:
    """Every silence Alertmanager holds, read through the door, expired ones included."""
    base, pin = endpoint()
    return read(silences_url(base), pin)


def report(
    code: int, silences: Callable[[], Sequence[JsonValue]] = read_silences
) -> int:
    """Print the active silences, and fold an unread Alertmanager into `monitors`' exit `code`.

    A problem elsewhere (1) wins; otherwise an unread Alertmanager exits PROBE_UNREADABLE, so
    two clean reads are the only exit 0. `silences` is the read, which a test replaces.
    """
    try:
        data = silences()
    except observability.Unreadable as exc:
        data = exc.message
    lines, am_code = format_silences(data)
    if lines:
        out = _sys.stderr if am_code == PROBE_UNREADABLE else _sys.stdout
        print("\n".join(["alertmanager silences:", *lines]), file=out)
    return code if code == 1 else max(code, am_code)
