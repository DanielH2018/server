"""Scrutiny: SMART freshness, SMART health, and NVMe wear.

Three arms that fail differently. Freshness catches a collector that stopped running; health
reads device_status, which freshness alone cannot see; and wear reads percentage_used, which
ships with thresh=100 so device_status will never warn on it.
"""

from dataclasses import replace

from datetime import datetime, timezone


from bridge.types import CheckResult
import checks.host_thermal
from _fake_sources import FakeSources


def _summary(*entries):
    return {e["device"]["wwn"]: e for e in entries}


def _dev(wwn, name, collector_date=None, archived=False, device_status=None, temp=None):
    dev = {"wwn": wwn, "device_name": name, "archived": archived}
    if device_status is not None:
        dev["device_status"] = device_status
    smart = {}
    if collector_date:
        smart["collector_date"] = collector_date
    if temp is not None:
        smart["temp"] = temp
    return {"device": dev, "smart": smart or None}


def test_scrutiny_fresh_device_is_ok():
    s = _summary(_dev("w1", "nvme0", "2026-06-06T06:00:00Z"))
    ok, msg = checks.host_thermal.scrutiny_freshness(
        s, 26, now=datetime(2026, 6, 6, 12, 0, tzinfo=timezone.utc)
    )
    assert ok
    assert "1 device" in msg


def test_scrutiny_stale_device_is_named():
    s = _summary(
        _dev("w1", "nvme0", "2026-06-04T06:00:00Z"),
        _dev("w2", "sda", "2026-06-06T06:00:00Z"),
    )
    result = CheckResult.of(
        checks.host_thermal.scrutiny_freshness(
            s, 26, now=datetime(2026, 6, 6, 12, 0, tzinfo=timezone.utc)
        )
    )
    ok, msg = result
    assert not ok
    assert "nvme0" in msg and "sda" not in msg
    assert result.details == ("nvme0 stale",)


def test_scrutiny_no_smart_data_is_down():
    s = _summary(_dev("w1", "nvme0"))
    ok, msg = checks.host_thermal.scrutiny_freshness(
        s, 26, now=datetime(2026, 6, 6, 12, 0, tzinfo=timezone.utc)
    )
    assert not ok
    assert "no SMART data" in msg


def test_scrutiny_archived_device_is_skipped():
    s = _summary(
        _dev("w1", "nvme0", "2026-06-06T06:00:00Z"),
        _dev("w2", "old-disk", "2020-01-01T00:00:00Z", archived=True),
    )
    ok, _ = checks.host_thermal.scrutiny_freshness(
        s, 26, now=datetime(2026, 6, 6, 12, 0, tzinfo=timezone.utc)
    )
    assert ok


def test_scrutiny_no_devices_is_down():
    ok, msg = checks.host_thermal.scrutiny_freshness({}, 26)
    assert not ok
    assert "no devices" in msg


def test_scrutiny_passing_device_is_healthy():
    s = _summary(_dev("w1", "nvme0", device_status=0))
    ok, msg = checks.host_thermal.scrutiny_health(s)
    assert ok
    assert "ok" in msg


def test_scrutiny_failed_smart_is_named():
    s = _summary(
        _dev("w1", "nvme0", device_status=1),
        _dev("w2", "sda", device_status=0),
    )
    result = CheckResult.of(checks.host_thermal.scrutiny_health(s))
    ok, msg = result
    assert not ok
    assert result.details == ("nvme0 failing",)
    assert "nvme0" in msg and "SMART self-assessment FAILED" in msg
    assert "sda" not in msg


def test_scrutiny_failed_threshold_is_named():
    s = _summary(_dev("w1", "nvme0", device_status=2))
    ok, msg = checks.host_thermal.scrutiny_health(s)
    assert not ok
    assert "attribute threshold breached" in msg


def test_scrutiny_missing_device_status_is_ok():
    # An API that omits device_status must not false-page.
    s = _summary(_dev("w1", "nvme0", "2026-06-06T06:00:00Z"))
    ok, _ = checks.host_thermal.scrutiny_health(s)
    assert ok


def test_scrutiny_archived_failing_device_is_skipped():
    s = _summary(_dev("w1", "old-disk", device_status=1, archived=True))
    ok, _ = checks.host_thermal.scrutiny_health(s)
    assert ok


def test_scrutiny_temp_ceiling_flags_only_when_enabled():
    s = _summary(_dev("w1", "nvme0", device_status=0, temp=70))
    assert checks.host_thermal.scrutiny_health(s, temp_max=0)[0]  # disabled -> ok
    ok, msg = checks.host_thermal.scrutiny_health(s, temp_max=60)
    assert not ok
    assert "70" in msg and "60" in msg


def _details(attrs=None, results=True):
    """The shape of /api/device/<wwn>/details, trimmed to what scrutiny_device_wear reads."""
    if not results:
        return {"data": {"smart_results": []}}
    return {"data": {"smart_results": [{"attrs": attrs or {}}]}}


def _attr(value):
    return {"percentage_used": {"attribute_id": "percentage_used", "value": value}}


def test_scrutiny_device_wear_reads_newest_result():
    d = {"data": {"smart_results": [{"attrs": _attr(7)}, {"attrs": _attr(3)}]}}
    assert checks.host_thermal.scrutiny_device_wear(d) == 7


def test_scrutiny_device_wear_missing_field_is_none():
    assert (
        checks.host_thermal.scrutiny_device_wear(
            _details(attrs={"temperature": {"value": 47}})
        )
        is None
    )
    assert checks.host_thermal.scrutiny_device_wear(_details(results=False)) is None
    assert checks.host_thermal.scrutiny_device_wear({}) is None
    assert checks.host_thermal.scrutiny_device_wear(None) is None


def test_scrutiny_device_wear_non_numeric_is_none():
    assert (
        checks.host_thermal.scrutiny_device_wear(_details(attrs=_attr("n/a"))) is None
    )


def test_scrutiny_wear_under_ceiling_is_ok():
    ok, msg = checks.host_thermal.scrutiny_wear_verdict(
        [("nvme0 (SHPP41-500GM)", 7)], 80
    )
    assert ok
    assert "7% used of 80%" in msg


def test_scrutiny_wear_over_ceiling_is_down():
    result = CheckResult.of(
        checks.host_thermal.scrutiny_wear_verdict(
            [("nvme0 (SHPP41-500GM)", 85), ("nvme0 (CT1000E100SSD8)", 0)], 80
        )
    )
    ok, msg = result
    assert not ok
    assert result.details == ("nvme0 (SHPP41-500GM) worn",)
    assert "SHPP41-500GM" in msg and "85% used > 80%" in msg
    assert "CT1000E100SSD8" not in msg


def test_scrutiny_wear_ceiling_disabled_never_fires():
    ok, msg = checks.host_thermal.scrutiny_wear_verdict([("nvme0", 99)], 0)
    assert ok
    assert "disabled" in msg


def test_scrutiny_wear_unreadable_is_inert_not_ok():
    # The recorded failure class: a check that cannot read its input must SAY so, not report the
    # healthy meaning. Passing is right (percentage_used is NVMe-only, so a SATA disk has none),
    # but the message has to name what is unwatched.
    ok, msg = checks.host_thermal.scrutiny_wear_verdict([("sda (WD40EFRX)", None)], 80)
    assert ok
    assert "INERT" in msg and "sda (WD40EFRX)" in msg


def test_scrutiny_wear_names_partially_unwatched_devices():
    ok, msg = checks.host_thermal.scrutiny_wear_verdict(
        [("nvme0", 7), ("sda", None)], 80
    )
    assert ok
    assert "INERT" not in msg
    assert "7% used" in msg and "sda (unwatched)" in msg


def test_scrutiny_wear_no_devices_is_inert():
    ok, msg = checks.host_thermal.scrutiny_wear_verdict([], 80)
    assert ok
    assert "INERT" in msg


def test_scrutiny_wear_devices_skips_archived_and_labels_by_model(cfg):
    # Both live drives report device_name "nvme0", one per host — the label has to carry the model
    # or the two are indistinguishable in the alert.
    src = FakeSources(get_json=lambda url: _details(attrs=_attr(7)))
    cfg = replace(cfg, SCRUTINY_URL="http://scrutiny:8080")
    summary = {
        "w1": {"device": {"device_name": "nvme0", "model_name": "SHPP41-500GM"}},
        "w2": {"device": {"device_name": "sda", "archived": True}},
    }
    devices = checks.host_thermal.scrutiny_wear_devices(cfg, src, summary)
    assert devices == [("nvme0 (SHPP41-500GM)", 7)]
    assert src.queries("get_json") == ["http://scrutiny:8080/api/device/w1/details"]


def test_a_failing_drive_is_named_while_another_drive_is_stale(cfg):
    failing = _dev("w1", "nvme0", "2026-06-06T11:00:00Z", device_status=1)
    failing["device"]["model_name"] = "SHPP41-500GM"
    stale = _dev("w2", "nvme0", "2026-06-05T06:00:00Z", device_status=0)
    stale["device"]["model_name"] = "CT1000E100SSD8"
    src = FakeSources(
        get_json=lambda url: {"data": {"summary": _summary(failing, stale)}}
    )
    result = CheckResult.of(
        checks.host_thermal.check_scrutiny(
            cfg, src, now=datetime(2026, 6, 6, 12, 0, tzinfo=timezone.utc)
        )
    )
    assert not result.ok
    assert result.msg.startswith("SMART health: nvme0 (SHPP41-500GM) (")
    assert "stale SMART data: nvme0 (CT1000E100SSD8) (" in result.msg
    assert result.details == (
        "nvme0 (CT1000E100SSD8) stale",
        "nvme0 (SHPP41-500GM) failing",
    )
    assert len(src.calls) == 1
