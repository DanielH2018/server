#!/usr/bin/env python3
"""Fetch + adapt Grafana community dashboards for headless (provisioned) use.

Companion to ``export_grafana_dashboards.py`` (live DB -> code): this script owns the
community boards (upstream = grafana.com); that one owns the custom boards (upstream = the
live Grafana DB). They write disjoint files in ``files/dashboards/`` and never clobber each
other (the exporter skips the uids seeded here).

The grafana role seeds a few community dashboards as code. Community exports assume the
interactive *Import* flow (which prompts for a datasource and populates template variables);
file-provisioning skips that, so a raw export shows "datasource not found" or empty panels.
This script adapts each export so it renders on first load with no manual clicks:

  1. Pin datasource references to the uids we provision (see datasources.yml.j2) — the
     grafana.com ``${DS_*}`` import placeholders are rewritten to the real uids.
  2. Give every template variable a working default so panels have data on load:
       * ``includeAll`` variables  -> "All" (``$__all``)
       * single-select query vars  -> first value resolved live from Prometheus
         (``label_values(...)``), with chained vars resolved in order.

Each board is pinned to a grafana.com REVISION (see ``DASHBOARDS``), so upstream cannot
move under a re-run.

This script SEEDS the boards; it does not refresh them. The committed board carries
post-fetch hand edits it does not reproduce (node-exporter-full's ``operstate="up"`` filter
and the repo's own tags), and step 2 picks each single-select default from whatever the live Prometheus answers that day.
A fresh fetch therefore differs from the committed JSON, and writing it would revert that
local work. So the script writes a board only when it is missing or when its
committed form already matches, and otherwise refuses, names the boards that differ, and
writes nothing:

    python3 scripts/grafana/fetch_grafana_dashboards.py

To take the upstream form deliberately (a revision bump), pass ``--overwrite``, then re-apply
the hand edits and read the diff before committing:

    python3 scripts/grafana/fetch_grafana_dashboards.py --overwrite

Reaches Prometheus through its cluster IngressRoute for the ``label_values`` lookups, the
same endpoint and DNS pin ``probe.py metric`` uses.
"""

import json
import re
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import sys as _sys

from lib import observability
from lib.cli_help import ArgumentParser
from lib.json_types import (
    JsonObject,
    as_object,
    as_object_list,
    object_or_empty,
    text_or,
)
from lib.observability import prom_endpoint
from lib.obs_api import prom_query_url

# Datasource uids we provision (adopted from the pre-existing hand-made datasources).
UID_BY_PLUGIN = {
    "prometheus": ("EGdsQqhVk", "Prometheus"),
    "loki": ("bf4q19tuivta8e", "Loki"),
}
# Pinned revision, never `latest`: a vendored board is a dependency, so a re-run must reproduce the
# committed bytes. Bump deliberately, in its own commit.
DASHBOARDS = {"node-exporter-full": (1860, 45)}
OUTDIR = Path("k8s/roles/observability/files/dashboards")

# A re-fetch writes to the folder the boards live in (foldersFromFilesStructure derives it from the
# path), not a duplicate at the root.
SUBDIR = {"node-exporter-full": "Infrastructure"}

# Panels removed because their metric has no data here (no NIC link-speed, battery, fan sensors).
# The second group needs collectors node_exporter ships DISABLED (`processes`, `interrupts`).
DROP_PANELS = {
    "node-exporter-full": {
        "Network Saturation",
        "Power Supply",
        "Hardware Fan Speed",
        "Systemd Units State",
        "Systemd Sockets Current",
        "Systemd Sockets Accepted",
        "Systemd Sockets Refused",
        # processes / interrupts / tcpstat collectors, all off by default
        "IRQ Detail",
        "PIDs Number and Limit",
        "Processes Detailed States",
        "TCP Socket Queue",
        "TCP Stat Persistent",
        "TCP Stat Transient",
        "Threads Number and Limit",
    },
}


def fetch(gnet_id: int, revision: int) -> JsonObject:
    """Download one grafana.com dashboard at a pinned revision.

    `revision` is never `latest`: the caller names the exact revision so a re-run returns the
    same bytes it returned last time. See the DASHBOARDS comment.
    """
    url = "https://grafana.com/api/dashboards/%d/revisions/%d/download" % (
        gnet_id,
        revision,
    )
    with urllib.request.urlopen(url, timeout=30) as r:
        return as_object(json.load(r), "grafana.com dashboard")


def prom_series(
    promql: str,
    endpoint: Callable[[], tuple[str, str | None]] = prom_endpoint,
    fetch_json: Callable[..., tuple[JsonObject, None] | tuple[None, int]] | None = None,
) -> list[JsonObject]:
    """Run `promql` against the cluster Prometheus and return its series list.

    Args:
        promql: the query to run.
        endpoint: the (base url, DNS pin) seam, `probe.py metric`'s own endpoint.
        fetch_json: the HTTP seam, returning (data, err); None reads through
            `observability.CLIENT`.

    Returns:
        The `data.result` list, or [] when the query could not be answered.
    """
    base, pin = endpoint()
    data, err = (fetch_json or observability.CLIENT.json_object)(
        prom_query_url(base, promql), resolve=pin
    )
    if err or data is None:
        return []
    return as_object_list(
        as_object(data["data"], "Prometheus response data")["result"],
        "Prometheus result",
    )


def prom_label_values(
    query: str,
    resolved: Mapping[str, str],
    series: Callable[[str], list[JsonObject]] = prom_series,
) -> list[str]:
    """Resolve a Grafana ``label_values(...)`` query to a sorted list of values.

    `resolved` maps already-resolved variable name -> chosen value, substituted into the
    query so chained variables (e.g. nodename depends on $job) resolve correctly. `series`
    is the Prometheus seam, taking the built PromQL and returning its series list.
    """
    for name, val in resolved.items():
        query = query.replace("${%s}" % name, val).replace("$" + name, val)
    m = re.match(r"\s*label_values\(\s*(.+?)\s*,\s*([a-zA-Z_]\w*)\s*\)\s*$", query)
    if m:
        selector, label = m.group(1), m.group(2)
        promql = "group by (%s)(%s)" % (label, selector)
    else:
        m = re.match(r"\s*label_values\(\s*([a-zA-Z_]\w*)\s*\)\s*$", query)
        if not m:
            return []
        label = m.group(1)
        promql = 'group by (%s)({__name__!=""})' % label  # rarely used; broad fallback
    # An unreachable Prometheus yields no default rather than raising, so one undefaulted variable
    # does not kill the run.
    result = series(promql)
    values = set()
    for s in result:
        value = text_or(object_or_empty(s["metric"]).get(label))
        if value:
            values.add(value)
    return sorted(values)


def adapt(name: str, d: JsonObject) -> tuple[str, dict[str, str]]:
    """Rewrite an imported dashboard's datasource/variable placeholders for this cluster.

    Resolves each `datasource`-type template variable and `${DS_*}`/`${ds_*}` import
    input to a live datasource uid, picks a default value for each `query`-type
    variable (or `All` when it allows one), and drops the panels named in
    `DROP_PANELS[name]`.

    Args:
        name: The dashboard's filename stem, used to key `DROP_PANELS`.
        d: The dashboard JSON, mutated in place.

    Returns:
        A tuple of the dashboard re-serialized as a JSON string (placeholders
        resolved) and the `resolved` map of query-variable name to chosen value.
    """
    placeholders: dict[str, str] = {}  # ${NAME} -> uid string
    resolved: dict[str, str] = {}  # var name -> chosen single value (for chaining)

    templating = object_or_empty(d.get("templating"))
    for v in as_object_list(templating.get("list"), "templating.list"):
        vtype = v.get("type")
        if vtype == "datasource":
            uid, text = UID_BY_PLUGIN.get(text_or(v.get("query")), (None, None))
            if uid:
                placeholders[text_or(v["name"])] = uid
                v["current"] = {"selected": True, "text": text, "value": uid}
                v["options"] = [{"selected": True, "text": text, "value": uid}]
        elif vtype == "query":
            if v.get("includeAll"):
                v["current"] = {"selected": True, "text": "All", "value": "$__all"}
                v["options"] = [{"selected": True, "text": "All", "value": "$__all"}]
            else:
                q = v.get("query")
                q = q.get("query") if isinstance(q, dict) else q
                vals = prom_label_values(text_or(q), resolved)
                if vals:
                    first = vals[0]
                    resolved[text_or(v["name"])] = first
                    v["current"] = {"selected": True, "text": first, "value": first}
                    v["options"] = [{"selected": True, "text": first, "value": first}]

    # also map any ${DS_*} import inputs to uids
    for i in as_object_list(d.get("__inputs"), "__inputs"):
        if i.get("type") == "datasource":
            uid, _ = UID_BY_PLUGIN.get(text_or(i.get("pluginId")), (None, None))
            if uid:
                placeholders[text_or(i["name"])] = uid

    # Drop the always-empty panels (top-level and nested inside collapsed rows).
    drop = DROP_PANELS.get(name, set())
    if drop:

        def keep(p: JsonObject) -> bool:
            return text_or(p.get("title")) not in drop

        kept = [p for p in as_object_list(d.get("panels"), "panels") if keep(p)]
        d["panels"] = [*kept]
        for p in kept:
            if p.get("panels"):
                p["panels"] = [
                    sp for sp in as_object_list(p["panels"], "panels") if keep(sp)
                ]

    d.pop("__inputs", None)
    d.pop("__requires", None)
    d["id"] = None  # let Grafana assign a local id; keep the stable `uid`

    # Same serialisation as export_grafana_dashboards.dump, so an unchanged revision re-fetches as a
    # no-op.
    s = json.dumps(d, indent=2, sort_keys=True, ensure_ascii=False)
    for ph, uid in placeholders.items():
        s = s.replace("${%s}" % ph, uid)
    leftover = re.findall(r"\$\{DS_[^}]*\}|\$\{ds_[^}]*\}", s)
    assert not leftover, (name, set(leftover))
    json.loads(s)  # must remain valid JSON
    return s, resolved


def main(
    argv: Sequence[str] | None = None,
    fetch: Callable[[int, int], JsonObject] = fetch,
    outdir: Path = OUTDIR,
    boards: Mapping[str, tuple[int, int]] = DASHBOARDS,
) -> int:
    """Seed every board in `boards`, refusing to overwrite one whose committed form differs.

    Every board is fetched and adapted before any is written, so a refusal leaves the whole
    set untouched rather than half-rewritten.

    Args:
        argv: command-line arguments; `--overwrite` takes the fetched form over a differing
            committed board.
        fetch: the grafana.com seam, taking (gnet_id, revision) and returning the JSON.
        outdir: the dashboards directory the boards are written under.
        boards: name -> (gnet_id, revision) of the boards to seed.

    Returns:
        0 when every board was written or already matched, 1 when it refused.
    """
    parser = ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="replace a committed board that differs from the fresh fetch, discarding "
        "its hand edits and committed variable defaults",
    )
    args = parser.parse_args(argv)

    planned = []  # (name, dest, text, resolved, state)
    for name, (gnet_id, revision) in boards.items():
        s, resolved = adapt(name, fetch(gnet_id, revision))
        text = s + "\n"
        dest = Path(outdir) / SUBDIR.get(name, "") / ("%s.json" % name)
        if not dest.exists():
            state = "missing"
        elif dest.read_text(encoding="utf-8") == text:
            state = "unchanged"
        else:
            state = "differs"
        planned.append((name, dest, text, resolved, state))

    differing = [dest for _, dest, _, _, state in planned if state == "differs"]
    if differing and not args.overwrite:
        print(
            "refusing to write: the committed form of these boards differs from a fresh "
            "fetch:",
            file=_sys.stderr,
        )
        for dest in differing:
            print("  %s" % dest, file=_sys.stderr)
        print(
            "The committed boards carry hand edits this script does not reproduce, and its "
            "variable defaults resolve against the live Prometheus, so writing them would "
            "revert local work (#2912). Nothing was written. Pass --overwrite to take the "
            "upstream form anyway, then re-apply the hand edits and read the diff.",
            file=_sys.stderr,
        )
        return 1

    for name, dest, text, resolved, state in planned:
        if state != "unchanged":
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
        print("%-20s %-9s defaults=%s" % (name, state, resolved or "{includeAll->All}"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
