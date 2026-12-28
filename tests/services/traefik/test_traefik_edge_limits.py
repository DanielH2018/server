"""How long a stopping edge waits for open connections."""

from _k8s_render import traefik_static_config


def test_a_stopping_edge_waits_two_seconds_for_open_connections() -> None:
    entry_points = traefik_static_config()["entryPoints"]
    waits = {
        name: entry_points[name]["transport"]["lifeCycle"]["graceTimeOut"]
        for name in ("http", "https")
    }
    assert waits == {"http": "2s", "https": "2s"}
