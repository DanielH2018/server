"""The janitorr row: scheduled-task errors in Loki, counted only past the startup grace."""

import checks.service
import pytest
from _fake_sources import FakeSources

HOUR = 3600.0
NOW = 1_800_000_000.0


def _run(cfg, started: float | None, count: float | None = 0):
    src = FakeSources(
        prom_scalar=lambda q: started,
        loki_count=lambda selector, window: count,
    )
    return checks.service.check_janitorr(cfg, src, now=NOW), src


def test_no_running_pod_is_up_without_a_loki_read(cfg):
    # The Workload Health rules own a janitorr that is not running.
    (ok, msg), src = _run(cfg, started=None)
    assert ok
    assert "no running janitorr pod" in msg
    assert [method for method, _ in src.calls] == ["prom_scalar"]


def test_errors_inside_the_startup_grace_are_not_read(cfg):
    (ok, msg), src = _run(cfg, started=NOW - 120, count=3)
    assert ok
    assert "startup grace" in msg
    assert [method for method, _ in src.calls] == ["prom_scalar"]


def test_an_error_past_the_grace_is_down(cfg):
    (ok, msg), _ = _run(cfg, started=NOW - 4 * HOUR, count=2)
    assert not ok
    assert "2 janitorr scheduled-task error(s)" in msg
    assert "kubectl -n homelab logs deploy/janitorr" in msg


def test_a_clean_log_past_the_grace_is_up(cfg):
    (ok, msg), _ = _run(cfg, started=NOW - 4 * HOUR, count=0)
    assert ok
    assert "up 4.0h" in msg


def test_no_matching_stream_reads_as_no_errors(cfg):
    (ok, _), _ = _run(cfg, started=NOW - 4 * HOUR, count=None)
    assert ok


def _unreachable(*_args):
    raise OSError("connection refused")


@pytest.mark.parametrize(
    "answers",
    [
        {"prom_scalar": _unreachable},
        {"prom_scalar": lambda q: NOW - 4 * HOUR, "loki_count": _unreachable},
    ],
    ids=["prometheus", "loki"],
)
def test_a_failed_read_leaves_the_row_up(cfg, answers):
    ok, msg = checks.service.check_janitorr(cfg, FakeSources(**answers), now=NOW)
    assert ok
    assert "connection refused" in msg


def test_the_window_starts_where_the_grace_ended(cfg):
    # A janitorr restarted 20 minutes ago must not count its own boot-race errors.
    _, src = _run(cfg, started=NOW - 20 * 60)
    [(_, (selector, window))] = [c for c in src.calls if c[0] == "loki_count"]
    assert selector == cfg.JANITORR_ERROR_SELECTOR
    assert window == "%ds" % (20 * 60 - cfg.JANITORR_STARTUP_GRACE_S)


def test_the_window_is_the_full_window_once_uptime_is_long(cfg):
    _, src = _run(cfg, started=NOW - 40 * HOUR)
    [(_, (_, window))] = [c for c in src.calls if c[0] == "loki_count"]
    assert window == "%ds" % cfg.JANITORR_WINDOW_S
