"""`probe.py alerts`, firing history from `ALERTS`, and the Loki transport `loki-query` uses."""

import json
from datetime import UTC, datetime

import pytest

from diagnostics.probe_lib import alerts
from diagnostics.probe_lib import subcommands
from diagnostics.probe_lib import metrics
from diagnostics.probe_lib import core
from lib import observability
from lib import obs_api
from lib.exit_codes import PROBE_UNREADABLE
from urllib.parse import parse_qs, urlparse


def _query_params(url):
    return parse_qs(urlparse(url).query)


def test_loki_query_url_with_range_adds_start_end_direction():
    url = obs_api.loki_query_url(
        "10.0.0.2", '{job="x"}', 5000, start=1000, end=2000, direction="forward"
    )
    assert "start=1000" in url and "end=2000" in url and "direction=forward" in url


def test_rows_from_loki_flattens_and_sorts_streams():
    data = {
        "data": {
            "result": [
                {"values": [["20", "b"], ["10", "a"]]},
                {"values": [["30", "c"]]},
            ]
        }
    }
    assert core._rows_from_loki(data) == [(10, "a"), (20, "b"), (30, "c")]


def test_rows_from_loki_handles_empty_and_missing_keys():
    assert core._rows_from_loki({}) == []
    assert core._rows_from_loki({"data": {"result": []}}) == []
    assert core._rows_from_loki({"data": {"result": [{"values": None}]}}) == []


# These pin the TRANSPORT: assertions on `loki_query_url` or `plan()` argv sit upstream of the
# defect, `run_query` building its URL with no window. Capture the url `fetch` is called with.


class _Seen(list):
    """The fetched urls, with the extra keyword arguments of each call beside them.

    Attributes:
        kwargs: each call's keyword arguments other than `resolve`.
        client: a client that records each read here and answers it with an empty result.
    """

    def __init__(self):
        super().__init__()
        self.kwargs = []
        self.client = observability.Client(fetch=self._fetch)

    def _fetch(self, url, resolve=None, **kwargs):
        self.append(url)
        self.kwargs.append(kwargs)
        return '{"status":"success","data":{"result":[]}}'


def test_run_query_sends_the_since_window_to_loki():
    seen = _Seen()
    ns = subcommands.build_parser().parse_args(
        ["loki-query", '{job="syslog"}', "--since", "3d", "--limit", "5000"]
    )
    assert metrics.run_query(ns, seen.client) == 0
    params = _query_params(seen[0])
    assert "start" in params and "end" in params
    span_s = (int(params["end"][0]) - int(params["start"][0])) / 1e9
    assert abs(span_s - 3 * 86400) < 2


def test_run_query_sends_the_until_window_to_loki():
    # --until moves the END back from now; the span is --since minus --until, and the end sits
    # --until before the clock, not at it.
    seen = _Seen()
    ns = subcommands.build_parser().parse_args(
        ["loki-query", "up", "--since", "8d", "--until", "3d"]
    )
    assert metrics.run_query(ns, seen.client) == 0
    params = _query_params(seen[0])
    start, end = int(params["start"][0]), int(params["end"][0])
    assert abs((end - start) / 1e9 - 5 * 86400) < 2
    window_start, _ = core.since_window_ns("3d")
    assert window_start is not None
    assert abs(window_start - end) < 2e9


def test_since_not_further_back_than_until_is_a_usage_error():
    with pytest.raises(core.UsageError):
        core.since_window_ns("1d", "2d")


def test_run_query_sends_timeout_only_when_asked():
    # The formatted path must hand --timeout down to fetch; unset leaves fetch its default.
    seen = _Seen()
    p = subcommands.build_parser()
    metrics.run_query(
        p.parse_args(["loki-query", "up", "--timeout", "120"]), seen.client
    )
    metrics.run_query(p.parse_args(["loki-query", "up"]), seen.client)
    assert seen.kwargs == [{"timeout": 120}, {}]


def test_run_query_sends_the_step_to_loki():
    seen = _Seen()
    ns = subcommands.build_parser().parse_args(
        [
            "loki-query",
            'count_over_time({job="k8s"}[5m])',
            "--since",
            "7d",
            "--step",
            "5m",
        ]
    )
    assert metrics.run_query(ns, seen.client) == 0
    assert _query_params(seen[0])["step"] == ["5m"]


def test_a_step_as_long_as_a_fixed_day_asks_for_one_value_at_its_end():
    seen = _Seen()
    argv = ["loki-query", 'count_over_time({job="k8s"}[1d])', "--step", "1d"]
    argv += ["--since", "2026-12-22T06:30", "--until", "2026-12-23T06:30"]
    assert (
        metrics.run_query(subcommands.build_parser().parse_args(argv), seen.client) == 0
    )
    assert "/loki/api/v1/query?" in seen[0]
    end = datetime(2026, 12, 23, 6, 30, tzinfo=UTC).timestamp()
    assert _query_params(seen[0])["time"] == [str(int(end * 1e9))]


def test_a_log_query_with_a_long_step_still_reads_a_range():
    seen = _Seen()
    argv = ["loki-query", '{job="k8s"} |= "x"', "--since", "1h", "--step", "1h"]
    assert (
        metrics.run_query(subcommands.build_parser().parse_args(argv), seen.client) == 0
    )
    assert "/loki/api/v1/query_range?" in seen[0]


def test_run_query_without_since_sends_no_window():
    assert core.since_window_ns(None) == (None, None)
    assert core.since_window_ns("") == (None, None)


def test_since_window_ns_span_matches_the_requested_duration():
    start, end = core.since_window_ns("2d")
    assert start is not None and end is not None
    assert abs((end - start) / 1e9 - 2 * 86400) < 2


def test_run_query_omits_direction_so_limit_keeps_the_newest_lines():
    # Loki's default `backward` is what makes --limit return the newest N, which format_loki
    # then sorts. `run_alerts` asks for that same end by name, since `alert_episodes`' own sort
    # already covers oldest-first episode reconstruction.
    seen = _Seen()
    ns = subcommands.build_parser().parse_args(
        ["loki-query", '{job="syslog"}', "--since", "6h"]
    )
    metrics.run_query(ns, seen.client)
    assert "direction=" not in seen[0]


def test_run_query_serves_metric_which_has_no_since_flag():
    # `metric`'s subparser has no --since and `run_query` serves both, so a bare `ns.since` would
    # kill every `probe.py metric`.
    seen = _Seen()
    ns = subcommands.build_parser().parse_args(["metric", "up"])
    assert not hasattr(ns, "since")
    assert metrics.run_query(ns, seen.client) == 0
    assert "/api/v1/query?" in seen[0]


# `probe.py alerts`: firing history from ALERTS

NOW = 1_780_000_000.0


def _series(name, service, times, severity="critical", **extra):
    labels = {"alertname": name, "service": service, "severity": severity, **extra}
    return {"metric": labels, "values": [[t, "1"] for t in times]}


def test_the_step_widens_past_a_week_to_stay_under_the_point_cap():
    assert alerts.step_seconds(1) == alerts.MIN_STEP_S
    assert alerts.step_seconds(30) * alerts.MAX_POINTS >= 30 * 86400


def test_the_range_url_reads_alerts_over_the_whole_window():
    params = _query_params(alerts.range_url("https://p", 2, NOW))
    assert params["query"] == [alerts.QUERY]
    assert float(params["end"][0]) - float(params["start"][0]) == 2 * 86400
    assert params["step"] == ["60s"]


def test_samples_one_step_apart_are_one_episode():
    times = [NOW, NOW + 60, NOW + 120]
    (episode,) = alerts.alert_episodes([_series("A", "x", times)], 60)
    assert (episode["first_s"], episode["last_s"], episode["samples"]) == (
        NOW,
        NOW + 120,
        3,
    )


def test_a_gap_longer_than_two_steps_splits_the_episode():
    times = [NOW, NOW + 60, NOW + 3600]
    episodes = alerts.alert_episodes([_series("A", "x", times)], 60)
    assert [e["first_s"] for e in episodes] == [NOW + 3600, NOW]


def test_a_pinned_gap_merges_what_the_step_gap_would_split():
    times = [NOW, NOW + 3600]
    assert len(alerts.alert_episodes([_series("A", "x", times)], 60, gap_s=3600)) == 1


def test_series_differing_only_in_unshown_labels_are_one_episode():
    """A per-cgroup alert fires as several series; printed apart they read as duplicates."""
    a = _series("ClaudeCgroupMemoryEvent", "daniel-server", [NOW], cgroup="a")
    b = _series("ClaudeCgroupMemoryEvent", "daniel-server", [NOW, NOW + 60], cgroup="b")
    (episode,) = alerts.alert_episodes([a, b], 60)
    assert episode["samples"] == 2


def test_each_check_of_a_general_rule_has_episodes_of_its_own():
    failed = [
        _series("CheckFailed", "daniel-box", [NOW], check=check)
        for check in ("docs-refresh", "ucf-dist")
    ]
    names = {e["alertname"] for e in alerts.alert_episodes(failed, 60)}
    assert names == {"CheckFailed/docs-refresh", "CheckFailed/ucf-dist"}
    assert alerts.keep_series(failed[1]["metric"], "ucf-dist", None)


def test_check_matches_the_service_as_well_as_the_alert_name():
    labels = {"alertname": "IngressProbeFailed", "service": "jellyfin"}
    assert alerts.keep_series(labels, "jelly", None)
    assert not alerts.keep_series(labels, "sonarr", None)


def test_pi_keeps_a_pi_job_or_a_pi_service_and_drops_the_rest():
    jobs = {"node-pi", "dockerd-pi"}
    assert alerts.keep_series({"job": "dockerd-pi", "service": "x"}, None, jobs)
    assert alerts.keep_series({"service": "daniel-pi"}, None, jobs)
    assert not alerts.keep_series({"job": "node", "service": "daniel-box"}, None, jobs)


def test_no_episode_renders_an_all_clear_naming_the_window():
    assert (
        alerts.format_alert_episodes([], 3, 60, NOW)
        == "no firing alerts in the last 3d"
    )


def test_a_shadow_episode_is_marked():
    series = _series(
        "TextfileCollectorError", "daniel-box", [NOW], "warning", shadow="true"
    )
    episodes = alerts.alert_episodes([series], 60)
    text = alerts.format_alert_episodes(episodes, 1, 60, NOW, show_all=True)
    assert text.splitlines()[-1].endswith(
        "daniel-box/TextfileCollectorError  warning shadow"
    )


def test_episodes_group_by_alert_with_the_still_firing_group_first():
    old = _series("Old", "svc-a", [NOW - 7200, NOW - 7140, NOW - 3600])
    live = _series("Live", "svc-b", [NOW - 120, NOW - 60, NOW])
    episodes = alerts.alert_episodes([old, live], 60)
    text = alerts.format_alert_episodes(episodes, 1, 60, NOW)
    head, _, *rows = text.splitlines()
    assert head.startswith(
        "3 firing episode(s) of 2 alert(s) (1 firing now, 1 cleared)"
    )
    assert head.endswith("--all to list every episode")
    assert [r.split()[0] for r in rows] == ["svc-b/Live", "svc-a/Old"]
    assert rows[1].split()[1] == "2x"
    assert "->" not in text


def _fetch_returns(reply, held_s=None):
    """A client that answers the ALERTS read with `reply`, and the retention-span read with `held_s` seconds."""

    def fetch(url, resolve=None):
        if "lowest_timestamp" in _query_params(url).get("query", [""])[0]:
            return json.dumps({"data": {"result": [{"value": [NOW, str(held_s)]}]}})
        if isinstance(reply, BaseException):
            raise reply
        return json.dumps(reply)

    return observability.Client(fetch=fetch)


def test_a_window_past_the_held_history_names_the_oldest_sample_age():
    warning = alerts.history_shortfall_warning(30, 22.6 * 86400)
    assert warning is not None
    assert "22.6d old" in warning and "30d requested" in warning


def test_a_window_the_history_covers_or_an_unread_span_warns_nothing():
    assert alerts.history_shortfall_warning(7, 22.6 * 86400) is None
    assert alerts.history_shortfall_warning(30, None) is None


def test_alerts_prints_the_episodes_it_read(capsys):
    body = {
        "status": "success",
        "data": {"result": [_series("PiHostDown", "daniel-pi", [NOW])]},
    }
    client = _fetch_returns(body)
    ns = subcommands.build_parser().parse_args(["alerts", "--days", "1"])
    assert alerts.run_alerts(ns, now=NOW, client=client) == 0
    assert "daniel-pi/PiHostDown" in capsys.readouterr().out


def test_alerts_all_lists_every_episode(capsys):
    body = {
        "status": "success",
        "data": {"result": [_series("PiHostDown", "daniel-pi", [NOW - 3600, NOW])]},
    }
    client = _fetch_returns(body)
    ns = subcommands.build_parser().parse_args(["alerts", "--days", "1", "--all"])
    assert alerts.run_alerts(ns, now=NOW, client=client) == 0
    out = capsys.readouterr().out
    assert out.count("daniel-pi/PiHostDown") == 2
    assert "--all" not in out


def test_alerts_that_cannot_read_prometheus_is_unreadable_not_an_all_clear(
    capsys,
):
    client = _fetch_returns(observability.Unreadable("curl: (7) Failed to connect"))
    ns = subcommands.build_parser().parse_args(["alerts"])
    assert alerts.run_alerts(ns, now=NOW, client=client) == PROBE_UNREADABLE
    assert "no firing alerts" not in capsys.readouterr().out


def test_alerts_over_a_window_past_retention_warns_on_stderr_not_stdout(
    capsys,
):
    client = _fetch_returns({"status": "success", "data": {"result": []}}, 22.6 * 86400)
    ns = subcommands.build_parser().parse_args(["alerts", "--days", "30", "--json"])
    assert alerts.run_alerts(ns, now=NOW, client=client) == 0
    out = capsys.readouterr()
    assert out.out.strip() == "[]"
    assert "22.6d old" in out.err
