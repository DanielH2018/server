"""Roll one day of each Pi-hole's query counts up into `dns.counts_daily`, and check it.

pihole-exporter reads both Pi-holes and Prometheus keeps what it reads. Its counts cover the
last 24 hours, so their value at the end of a UTC day is that day's count. Each row is one
count over the day, per instance: the day's total and blocked queries and client count, and
each client's queries.

Stdlib only, so the repo's tests import it without Airflow.

Typical usage example:

    window = held_window(day)
    rows = day_rows(window, lambda query: fetch_instant(PROM_URL, query))
"""

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import date

from .prom_rollup import DayWindow
from .warehouse import DayNotHeld

# The `instance` column's value for each Pi-hole, by the exporter's `hostname` label.
INSTANCES = {
    "pihole.homelab.svc.cluster.local": "pihole",
    "pihole-2-web.homelab.svc.cluster.local": "pihole-2",
}
MIN_DAILY_QUERIES = 1000
# pihole-exporter's TOP_CLIENTS_COUNT (k8s/roles/pihole-exporter/builder.py).
LISTED_CLIENTS = 50
# The exporter reads a live Pi-hole's total and its clients one after the other, so the
# clients may add up to a little more than the total.
CLIENT_SUM_TOLERANCE = 0.02

TOTAL_SERIES = {
    "queries": "pihole_dns_queries_today",
    "blocked": "pihole_ads_blocked_today",
    "clients": "pihole_unique_clients",
}
CLIENT_SERIES = "pihole_top_sources"

SCHEMA = "dns"
COUNTS_TABLE = f"{SCHEMA}.counts_daily"
COUNTS_COLUMNS = ("day", "instance", "kind", "key", "label", "n")
DDL = (
    f"CREATE TABLE IF NOT EXISTS {COUNTS_TABLE} (day date NOT NULL, instance text NOT NULL, "
    "kind text NOT NULL, key text NOT NULL, label text NOT NULL, n bigint NOT NULL, "
    "PRIMARY KEY (day, instance, kind, key))",
)


def day_query(series: str, window: DayWindow) -> str:
    """`series`' last value in the ten minutes before the day's end."""
    return f"last_over_time({series}[10m] @ {window.start + 86400})"


def day_rows(window: DayWindow, fetch: Callable[[str], list[dict]]) -> list[tuple]:
    """Every `counts_daily` row for the day, reading each instant query through `fetch`.

    An address that changed its name within those ten minutes comes back once per name, each
    with its whole count, so it gives one row with the larger count and the first name.

    Raises:
      DayNotHeld: An instance's list lacks a client it counted, as on a day the exporter
        listed fewer than `LISTED_CLIENTS`. Loading it would drop clients from the day.
    """
    rows = []
    for key, series in TOTAL_SERIES.items():
        for result in fetch(day_query(series, window)):
            instance = INSTANCES[result["metric"]["hostname"]]
            rows.append((window.day, instance, "total", key, "", _count(result)))
    clients: dict[tuple[str, str], tuple[str, int]] = {}
    for result in fetch(day_query(CLIENT_SERIES, window)):
        labels = result["metric"]
        address = (INSTANCES[labels["hostname"]], labels["source"])
        label, n = clients.get(address, ("", 0))
        clients[address] = (
            label or labels.get("source_name", ""),
            max(n, _count(result)),
        )
    listed = Counter(instance for instance, _ip in clients)
    for _day, instance, _kind, key, _label, counted in rows:
        if key == "clients" and listed[instance] < min(counted, LISTED_CLIENTS):
            raise DayNotHeld(
                f"pihole-exporter listed {listed[instance]} of {instance}'s "
                f"{counted} clients"
            )
    rows += [
        (window.day, instance, "client", ip, label, n)
        for (instance, ip), (label, n) in clients.items()
    ]
    return rows


def _count(result: Mapping) -> int:
    return round(float(result["value"][1]))


def quality_problems(
    day: date,
    rows: Sequence[Mapping],
    instances: Sequence[str] = tuple(INSTANCES.values()),
) -> list[str]:
    """Every reason the day's `counts_daily` rows are not trustworthy; empty when they are.

    Each instance answers DNS for the whole LAN all day, so a quiet instance was not read,
    and clients that add up to well over the total were counted twice.
    """
    totals = {
        (row["instance"], row["key"]): row["n"]
        for row in rows
        if row["kind"] == "total"
    }
    client_sums: dict[str, int] = {}
    for row in rows:
        if row["kind"] == "client":
            client_sums[row["instance"]] = (
                client_sums.get(row["instance"], 0) + row["n"]
            )
    problems = []
    for instance in instances:
        queries = totals.get((instance, "queries"), 0)
        if queries < MIN_DAILY_QUERIES:
            problems.append(
                f"{day}: {instance} answered {queries} queries, under {MIN_DAILY_QUERIES}"
            )
        if client_sums.get(instance, 0) > queries * (1 + CLIENT_SUM_TOLERANCE):
            problems.append(
                f"{day}: {instance}'s clients sum to {client_sums[instance]}, "
                f"over its {queries} queries"
            )
    return problems
