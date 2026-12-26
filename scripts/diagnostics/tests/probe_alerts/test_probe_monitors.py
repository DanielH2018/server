"""`probe.py monitors`: what is down, from `ALERTS` and Alertmanager."""

from diagnostics.probe_lib import monitors
from lib.exit_codes import PROBE_UNREADABLE

WATCHDOG = {"alertname": "Watchdog", "service": "observability", "severity": "info"}


def _vector(*label_sets, value="1"):
    result = [{"metric": labels, "value": [0, value]} for labels in label_sets]
    return {"status": "success", "data": {"result": result}}


def _alert(name, service, severity, **extra):
    return {"alertname": name, "service": service, "severity": severity, **extra}


def test_only_the_watchdog_firing_is_clean():
    lines, code = monitors.format_alerts(_vector(WATCHDOG), [])
    assert code == 0
    assert lines == ["0 paging alert(s) firing"]


def test_a_firing_critical_alert_is_flagged_under_its_severity_and_service():
    data = _vector(WATCHDOG, _alert("IngressProbeFailed", "jellyfin", "critical"))
    lines, code = monitors.format_alerts(data, [])
    assert code == 1
    assert lines == [
        "1 paging alert(s) firing",
        "critical:",
        "  jellyfin: IngressProbeFailed",
    ]


def test_a_shadow_alert_is_listed_and_not_counted():
    shadow = _alert("TextfileCollectorError", "daniel-box", "warning", shadow="true")
    lines, code = monitors.format_alerts(_vector(WATCHDOG, shadow), [])
    assert code == 0
    assert "  daniel-box: TextfileCollectorError{severity=warning}" in lines
    assert lines[0] == "0 paging alert(s) firing"


def test_a_reason_shared_by_services_prints_once_and_a_repeat_collapses():
    shared = [
        _alert("RkhunterScanFailed", host, "warning")
        for host in ("daniel-box", "daniel-pi", "daniel-server")
    ]
    escalation = _alert("WarningUnresolved", "alert-escalation", "warning")
    data = _vector(WATCHDOG, *shared, escalation, {**escalation, "instance": "b"})
    lines, code = monitors.format_alerts(data, [])
    assert code == 1
    assert lines == [
        "5 paging alert(s) firing",
        "warning:",
        "  RkhunterScanFailed: daniel-box, daniel-pi, daniel-server",
        "  alert-escalation: WarningUnresolved x2",
    ]


def test_two_failing_checks_on_one_host_are_two_lines():
    failed = [
        _alert("CheckFailed", "daniel-box", "warning", check=check)
        for check in ("docs-refresh", "apt-autoremove")
    ]
    lines, _ = monitors.format_alerts(_vector(WATCHDOG, *failed), [])
    assert lines[2:] == [
        "  daniel-box: CheckFailed/apt-autoremove",
        "  daniel-box: CheckFailed/docs-refresh",
    ]


def test_an_info_alert_is_a_note_and_not_counted():
    info = _alert("CertExpiringSoon", "traefik", "info")
    lines, code = monitors.format_alerts(_vector(WATCHDOG, info), [])
    assert code == 0
    assert "notes (not paging):" in lines


def test_no_watchdog_is_unreadable_rather_than_clean():
    """An empty `ALERTS` is also what a dead rule evaluator returns (failure class 3)."""
    lines, code = monitors.format_alerts(_vector(), [])
    assert code == PROBE_UNREADABLE
    assert lines[0].startswith("Watchdog is not firing")


def test_an_unread_alerts_response_is_unreadable():
    lines, code = monitors.format_alerts("curl: (7) Failed to connect", [])
    assert code == PROBE_UNREADABLE
    assert lines == ["  ALERTS unread: curl: (7) Failed to connect"]


def _held(*label_sets):
    return [{"labels": labels} for labels in label_sets]


def test_an_alert_only_alertmanager_holds_is_flagged():
    """The loki-homelab ruler sends straight to Alertmanager, so `ALERTS` never carries it."""
    oom = _alert("HostOutOfMemoryKill", "host-syslog", "warning")
    lines, code = monitors.format_alerts(_vector(WATCHDOG), _held(WATCHDOG, oom))
    assert code == 1
    assert "  host-syslog: HostOutOfMemoryKill (Alertmanager only)" in lines


def test_an_alert_in_both_alerts_and_alertmanager_is_counted_once():
    probe = _alert("IngressProbeFailed", "jellyfin", "critical")
    lines, code = monitors.format_alerts(_vector(WATCHDOG, probe), _held(probe))
    assert code == 1
    assert lines[:3] == [
        "1 paging alert(s) firing",
        "critical:",
        "  jellyfin: IngressProbeFailed",
    ]


def test_an_unread_alertmanager_is_unreadable_rather_than_clean():
    lines, code = monitors.format_alerts(
        _vector(WATCHDOG), "curl: (7) Failed to connect"
    )
    assert code == PROBE_UNREADABLE
    assert lines[-1] == "  Alertmanager alerts unread: curl: (7) Failed to connect"
