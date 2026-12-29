"""The soak Job script's alert leg, scope, connection and revision check.

Each case is D5's step 16 (D5.3b1), with the red half the plan names. `_soak_world.World` is
the promotion every case starts from.

Run: uv run pytest scripts/renderer/tests/flux_jobs/test_flux_soak_scope.py
"""

import json

import pytest

import flux_soak
from _soak_world import OTHER, R, T0, alert, answered, iso, run


# Step 16: alerts.


@pytest.mark.parametrize(
    ("labels", "active", "fails"),
    [
        (alert(), T0 - 60, False),
        (alert(), T0 + 60, True),
        (alert(severity="warning", verify="true"), T0 + 60, True),
        (alert(shadow="true"), T0 + 60, False),
        (alert(soak="false"), T0 + 60, False),
        (alert(alertname="Watchdog"), T0 + 60, False),
    ],
    ids=[
        "critical-before-t0",
        "critical-after-t0",
        "verify-warning",
        "shadow",
        "soak-false",
        "watchdog",
    ],
)
def test_an_alert_fails_only_when_critical_or_verify_and_active_after_t0(
    world, tmp_path, labels, active, fails
):
    world.alerts = [(labels, active)]
    assert run(world, tmp_path)[0] == int(fails)


def test_a_critical_alert_still_pending_after_t0_passes(world, tmp_path):
    # The red half: ALERTS_FOR_STATE alone lists a pending alert beside the firing ones.
    world.pending_alerts = [(alert(), T0 + 60)]
    assert run(world, tmp_path) == (0, "")


@pytest.mark.parametrize("state", ["firing", "pending"])
@pytest.mark.parametrize(("restarted", "code"), [(T0 + 70, 0), (T0 - 600, 1)])
def test_an_alert_active_at_t0_reactivated_by_a_prometheus_restart_passes(
    world, tmp_path, restarted, code, state
):
    # The red half: with Prometheus up since before T0, the same activeAt is a new alert.
    world.prometheus_started = restarted
    world.alerts = [(alert(alertname="AlertmanagerNotificationsFailing"), T0 + 80)]
    world.active_at_t0 = [(alert(alertname="AlertmanagerNotificationsFailing"), state)]
    assert run(world, tmp_path)[0] == code


# Step 16: the scope.


def test_an_alert_outside_the_changed_set_passes(world, tmp_path):
    world.alerts = [(alert(service="sonarr"), T0 + 60)]
    assert run(world, tmp_path) == (0, "")


@pytest.mark.parametrize(
    "break_base",
    [
        lambda w: setattr(w, "base_verified", False),
        lambda w: setattr(w, "base_revision", R),
        lambda w: setattr(w, "old", "not a digests file"),
    ],
    ids=["unverified", "base-names-r", "malformed"],
)
def test_a_base_that_cannot_be_used_widens_the_scope_to_the_fleet(
    world, tmp_path, break_base
):
    # The red half of the case above: a soak that ignored the scope would pass both or fail both.
    world.alerts = [(alert(service="sonarr"), T0 + 60)]
    break_base(world)
    assert run(world, tmp_path) == (1, "failed-services: sonarr\n")


def test_an_empty_changed_set_exits_0_at_once_and_marks_no_deploy(
    world, tmp_path, capsys
):
    world.new = world.old
    assert run(world, tmp_path) == (0, "")
    assert "event=deploy" not in capsys.readouterr().out
    assert world.sleeps == []
    assert not any(path.endswith("/pods") for path in world.reads_of)


# Step 16: the connection and the revision.


@pytest.mark.parametrize(
    ("answer", "is_transient"),
    [
        ("503", True),
        ("429", True),
        ("reset", True),
        ("cut", True),
        ("200", True),
        ("403", False),
    ],
    ids=["503", "429", "reset", "cut-off", "empty-body", "403"],
)
def test_only_an_answer_a_later_read_may_better_reads_as_transient(
    tmp_path, answer, is_transient
):
    error = answered(tmp_path, answer)
    assert isinstance(error, flux_soak.TransientError) is is_transient


def _live(tmp_path, url: str) -> flux_soak.Reads:
    token = tmp_path / "token"
    token.write_text("t")
    return flux_soak.live_reads(url.rstrip("/"), str(token))


def test_well_formed_answers_give_the_start_time_and_the_series(tmp_path, serve):
    series = [{"metric": {"pod": "a"}, "value": [T0, "1"]}]
    data = {"startTime": iso(T0), "result": series}
    body = json.dumps({"status": "success", "data": data}).encode()
    reads = _live(tmp_path, serve(body=body))
    assert (reads.prometheus_start(), reads.query("up", None)) == (T0, series)


@pytest.mark.parametrize(
    "body",
    [
        {"status": "success", "data": None},
        {"status": "success", "data": {"result": None}},
        {"status": "error", "error": "the query timed out"},
    ],
    ids=["null-data", "null-result", "error-status"],
)
def test_a_null_or_error_query_answer_is_a_final_soak_error(tmp_path, serve, body):
    reads = _live(tmp_path, serve(body=json.dumps(body).encode()))
    with pytest.raises(flux_soak.SoakError, match=r"data|result|timed out") as raised:
        reads.query("up", None)
    assert not isinstance(raised.value, flux_soak.TransientError)


@pytest.mark.parametrize(("named", "code"), [(R, 0), (OTHER, 1)])
def test_the_revision_check_reads_the_origin_key(world, tmp_path, named, code):
    # The red half: `artifact.revision` is `prod@sha256:...`, so a check on it fails both.
    world.homelab_revision = named
    world.new = world.old
    result = run(world, tmp_path)
    assert result[0] == code
    assert (OTHER in result[1]) == bool(code)
