"""`host_packages` (Host Packages — Status): the host-package builder's two page arms.

The builder runs on daniel-box every 2 minutes and publishes two textfile series through the
node exporter. The fetch timestamp ages when the timer dies, the token is missing or `git fetch`
keeps failing, because a failed fetch writes nothing. The unbuilt-since series carries the cause
in its `reason` and `sha` labels, and its value is non-zero while a commit stays unbuilt. In each
unbuilt case the builder exits 0, so only this row reports it. The exporter-suppression pair is
in test_check_exporters.py.
"""

import pytest

import checks.host_packages
from _fake_sources import FakeSources

NOW = 1_780_000_000.0
SHA = "0123456789ab"


def _unbuilt(since, reason="ok", sha=SHA):
    return ({"reason": reason, "sha": sha}, float(since))


def _run(cfg, fetch_age_s, unbuilt, drift=()):
    """Run the check with a fetch `fetch_age_s` old (None = absent) and these series."""
    fetch = None if fetch_age_s is None else NOW - fetch_age_s
    rows = {"homelab_builder_unbuilt": unbuilt, "homelab_host_reconcile_drift": drift}
    src = FakeSources(
        prom_scalar=lambda q: fetch,
        prom_vector=lambda q: next(list(v) for k, v in rows.items() if k in q),
    )
    return checks.host_packages.check_host_packages(cfg, src, now=NOW)


@pytest.mark.parametrize(
    ("age_s", "ok"),
    [
        pytest.param(31 * 60, False, id="fetch_31m_old_is_red"),
        pytest.param(60, True, id="fetch_1m_old_is_green"),
        pytest.param(30 * 60, True, id="fetch_at_the_bound_is_green"),
        pytest.param(None, False, id="fetch_absent_is_red"),
    ],
)
def test_the_fetch_arm(cfg, age_s, ok):
    result_ok, msg = _run(cfg, age_s, [_unbuilt(0)])
    assert result_ok is ok, msg
    if not ok:
        assert "fetch" in msg


@pytest.mark.parametrize(
    ("past_bound_s", "ok"),
    [
        pytest.param(+60, False, id="unbuilt_past_the_bound_is_red"),
        pytest.param(-60, True, id="unbuilt_inside_the_bound_is_green"),
    ],
)
def test_the_lag_arm(cfg, past_bound_s, ok):
    since = NOW - cfg.BUILDER_MAX_LAG_S - past_bound_s
    result_ok, msg = _run(cfg, 60, [_unbuilt(since, reason="no-green")])
    assert result_ok is ok, msg
    # Green or red, the message names why the commit is unbuilt.
    assert "reason=no-green" in msg and f"sha={SHA}" in msg


def test_the_oldest_unbuilt_series_is_judged_when_a_label_change_leaves_two(cfg):
    old = NOW - cfg.BUILDER_MAX_LAG_S - 600
    fresh = _unbuilt(NOW - 60, reason="ok", sha="newsha")
    ok, msg = _run(cfg, 60, [fresh, _unbuilt(old, reason="ci", sha="oldsha")])
    assert not ok
    assert "reason=ci" in msg and "sha=oldsha" in msg


def test_an_absent_unbuilt_series_is_red(cfg):
    ok, msg = _run(cfg, 60, [])
    assert not ok and "unbuilt-since series absent" in msg


# Reconcile drift is named in the message, never a verdict.


def _drift(host, arm, count):
    return ({"host": host, "arm": arm}, float(count))


def test_a_non_zero_drift_count_is_named_in_the_message_without_going_down(cfg):
    ok, msg = _run(
        cfg,
        60,
        [_unbuilt(0)],
        [_drift("daniel-pi0", "ufw", 2), _drift("daniel-box", "legacy", 1)],
    )
    assert ok, msg
    assert "drift: daniel-box legacy=1, daniel-pi0 ufw=2" in msg
