"""netpol-baseline's probe target table: the rows themselves must be well formed.

The verify Job and its `gate` initContainer both read `netpol_baseline_probe_active`, so a row is
gated and dialled from one list. The Job's rendering of that list, and the lever that picks each
plane's rows, are pinned by
`k8s/roles/netpol-baseline/tests/test_netpol_baseline_verify.py`.
"""

from collections.abc import Sequence

from lib.estate import shared_vars
from lib import yaml_fast
from _helpers import K8S_ROLES
from lib.render_guard import k8s_services

ROLE = K8S_ROLES / "netpol-baseline"
DEFAULTS = yaml_fast.safe_load((ROLE / "defaults" / "main.yml").read_text())
TARGETS = DEFAULTS["netpol_baseline_probe_targets"]


def test_every_plane_names_a_namespace() -> None:
    """The gate reads a row's EndpointSlice in `netpol_baseline_probe_namespaces[plane]`, so a
    plane missing from the map fails the Job at the gate rather than in a render."""
    planes = {r["plane"] for r in TARGETS}
    assert planes == {"homelab", "observability", "flux-system"}
    assert planes <= set(DEFAULTS["netpol_baseline_probe_namespaces"])


def test_terraria_is_absent_while_its_start_is_refused() -> None:
    """The Games panel refuses to start terraria, so gating it on a ready endpoint can only fail.

    One direction only. Lifting the refusal does not require the row: its `expect: open` leg
    dials :7777, which can crash a 1.4.5.7 or 1.4.5.8 server, so the row comes back only once
    issue #10694's connect-and-drop repro crashes no server under the pinned image.
    defaults/main.yml records the decision.
    """
    games = shared_vars()["game_servers"]
    [terraria] = [g for g in games if g["name"] == "terraria"]
    services = {r["service"] for r in TARGETS}
    if terraria.get("start_refused"):
        assert "terraria" not in services, (
            "the Games panel refuses to start terraria but it is still a probe target, so "
            "every revision's verify Job fails its readiness gate"
        )


def _refused_rows_without_policy(rows: list[dict]) -> set[str]:
    return {
        r["service"]
        for r in rows
        if r.get("expect") == "refused" and not r.get("policy")
    }


def test_every_refused_row_names_its_policy() -> None:
    """A refused leg's failure message prints the row's `policy`, the fence that let the
    connection through. A row without the key fails the Job with a message naming none, and
    only on netpol-baseline's real revision."""
    assert not _refused_rows_without_policy(TARGETS), (
        f"refused rows with no `policy`: {sorted(_refused_rows_without_policy(TARGETS))}. "
        "Name the NetworkPolicy template or netpol_from entry that should refuse the probe."
    )
    # The check above can go red: a refused row without the key is found.
    unnamed = {
        "service": "sonarr-two",
        "plane": "homelab",
        "port": 1,
        "expect": "refused",
    }
    assert _refused_rows_without_policy([*TARGETS, unnamed]) == {"sonarr-two"}


def _portless_rows_without_a_port_to_read(
    rows: list[dict], entries: Sequence[dict]
) -> set[str]:
    """Rows that dial a port they name nowhere, so `entry_port(service)` raises on `entries`."""
    ports = {e["name"]: e.get("port") for e in entries}
    return {
        r["service"]
        for r in rows
        if "expect" in r
        and "port" not in r
        and "service_port" not in r
        and not ports.get(r["service"])
    }


def test_every_portless_row_names_an_entry_with_a_port_is_clean() -> None:
    """A dialling row without `port` reads its entry's through `entry_port`, which raises on a miss.

    No such row exists on the real table, so the check also has to find the rows it skips and
    flag a dialling row added to the real table.
    """
    entries = k8s_services()
    assert {"grafana", "tempo", "speedtest"} <= {
        r["service"] for r in TARGETS if "port" not in r
    }
    assert not _portless_rows_without_a_port_to_read(TARGETS, entries)
    retired = {"service": "uptime-kuma", "expect": "refused"}
    assert _portless_rows_without_a_port_to_read([*TARGETS, retired], entries) == {
        "uptime-kuma"
    }


def test_a_portless_row_with_no_port_to_read_is_flagged() -> None:
    rows = [
        {"service": "portless", "expect": "refused"},
        {"service": "absent", "expect": "refused"},
        {"service": "ported", "expect": "refused"},
        {"service": "not-dialled"},
    ]
    entries = [{"name": "portless"}, {"name": "ported", "port": 1}]
    assert _portless_rows_without_a_port_to_read(rows, entries) == {
        "portless",
        "absent",
    }
