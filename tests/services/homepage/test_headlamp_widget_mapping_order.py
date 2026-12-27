#!/usr/bin/env python3
"""The Headlamp tile's widget mappings must stay in the query's operand order.

homepage's `customapi` widget takes ONE url, so the Headlamp tile's cluster counters arrive as
a single PromQL query whose operands are joined with `or`. In `display: block` mode homepage
pairs a value to its label by ARRAY POSITION — `data.result.0.value.1` is whatever operand
Prometheus happened to return first — so the label list and the operand order in
`homepage_k8s_headlamp_cluster_query` are one fact written in two places.

Edit either alone and the tile keeps rendering plausible numbers under the wrong headings.
Nothing else catches it: the YAML is valid, the manifest schema is satisfied, the URL still
returns HTTP 200, and `probe.py health homepage` reports a healthy pod. Only a human reading a
three-figure count under DOWN would notice, and only if they knew the cluster was healthy.

Both halves come out of the RENDERED tile (`_homepage_config`), which is what the pod is served.

This is the executable form of the `# DECIDED:` marker in services.yaml.j2, which accepts
positional pairing so the tile matches every other widget on the dashboard.

Run: uv run pytest tests/services/homepage/test_headlamp_widget_mapping_order.py
"""

import re
from urllib.parse import parse_qs, urlparse

from _homepage_config import tiles

TILE = "Headlamp"

# Anchored on the `"k",` destination label, not `label_replace(`: counter expressions contain
# quotes, and a non-greedy span would stop at the first inner quote.
LABEL_REPLACE_RE = re.compile(r'"k",\s*"([^"]+)"')
# `data.result.<n>.value.1` — the array position a mapping reads.
RESULT_FIELD_RE = re.compile(r"^data\.result\.(\d+)\.value\.1$")


def headlamp_widget() -> dict:
    """The Headlamp tile's widget config, as the pod is served it."""
    bodies = [body for name, body in tiles() if name == TILE]
    assert len(bodies) == 1, (
        f"expected one {TILE} tile in services.yaml, got {len(bodies)}"
    )
    widget = bodies[0].get("widget") or {}
    assert widget.get("type") == "customapi", (
        f"the {TILE} tile is no longer a customapi widget, got {widget.get('type')!r} — "
        "positional pairing is a customapi/display:block property"
    )
    return widget


def query_names() -> list[str]:
    """The counter names in the order the query's `or` operands produce them."""
    url = urlparse(headlamp_widget()["url"])
    queries = parse_qs(url.query)["query"]
    assert len(queries) == 1, (
        f"expected one PromQL query in the widget url, got {queries}"
    )
    return LABEL_REPLACE_RE.findall(queries[0])


def widget_mappings() -> list[tuple[int, str]]:
    """(array index, label) for each positional block mapping on the Headlamp tile."""
    out = []
    for mapping in headlamp_widget().get("mappings") or []:
        if match := RESULT_FIELD_RE.match(str(mapping.get("field", ""))):
            out.append((int(match.group(1)), mapping.get("label")))
    return out


def test_mapping_labels_match_query_order():
    """Label N names the query's Nth `or` operand, and no operand collapses into another.

    `or` is set union over series signatures, so a repeated name returns one series for the pair.
    """
    names = query_names()
    assert names and len(names) == len(set(names)), names
    assert widget_mappings() == list(enumerate(names)), (
        "the tile would render a number under the wrong heading"
    )
