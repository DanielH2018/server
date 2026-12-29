"""A task's log link opens that attempt's pod in Loki, around the time the attempt ran."""

import json
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
from dags.homelab_warehouse import log_link

ENV = {
    "GRAFANA_URL": "https://grafana.local.example.com",
    "GRAFANA_LOKI_UID": "uid1",
    "AIRFLOW__KUBERNETES_EXECUTOR__NAMESPACE": "homelab",
}
START = datetime(2026, 12, 26, 16, 0, tzinfo=timezone.utc)
END = datetime(2026, 12, 26, 16, 10, tzinfo=timezone.utc)


def _pane(url: str) -> dict:
    return json.loads(parse_qs(urlsplit(url).query)["panes"][0])["log"]


def test_the_link_selects_the_attempts_pod_around_its_run():
    url = log_link.explore_url(ENV, "dns-daily-rollup-load-8a92tku8", START, END)

    pane = _pane(url)
    assert url.startswith("https://grafana.local.example.com/explore?")
    assert pane["datasource"] == "uid1"
    assert pane["queries"][0]["expr"] == (
        '{namespace="homelab", pod="dns-daily-rollup-load-8a92tku8"}'
    )
    assert pane["range"] == {
        "from": str(int(START.timestamp() - 300) * 1000),
        "to": str(int(END.timestamp() + 300) * 1000),
    }


def test_a_running_attempts_range_ends_now():
    url = log_link.explore_url(ENV, "nfl-pbp-load-hfo9sy5i", START, None)

    assert _pane(url)["range"]["to"] == "now"


@pytest.mark.parametrize(
    ("env", "hostname"),
    [
        pytest.param({}, "nfl-pbp-load-hfo9sy5i", id="no Grafana named"),
        pytest.param(ENV, "", id="no pod ran the attempt"),
    ],
)
def test_there_is_no_link_without_a_grafana_or_a_pod(env, hostname):
    assert log_link.explore_url(env, hostname, START, END) == ""
