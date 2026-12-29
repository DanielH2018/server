"""The filter adding the deploy-annotation query to a provisioned Grafana dashboard.

observability's `builder_lib/grafana.py:dashboards` passes every board under
`files/dashboards/` through `grafana_deploy_annotated` as it renders the board's ConfigMap, so
the ConfigMap is a render and no task stages the boards on the node (D5's imperative-ConfigMap
row). The query reads the line the soak Job prints when a Flux promotion passes or fails.

Grafana has no global annotation setting: an annotation query lives in each dashboard's own
JSON. Editing every file by hand, and every future board too, is the kind of fan-out that gets
half-done, so the query is injected at render time instead.

The source JSON under `files/dashboards/` is never touched and never carries the query.
`scripts/grafana/export_grafana_dashboards.py` round-trips boards from the Grafana UI back into
it, and drops the query on the way. A board file that declares it anyway fails the render,
because its copy would go stale behind a query this filter changes.

`lib.guard_jinja_env` registers it so a `ValueError` fails the render as
`FilterError("grafana_deploy_annotated: ...")` before any apply.
"""

import json


# The exporter drops the annotation of this name, so it is the one the render adds.
ANNOTATION_NAME = "Deploys"


def build_annotation(uid: str, expr: str) -> dict:
    """The annotation query, as Grafana's dashboard JSON expects it.

    `logfmt` is what makes the text useful: without it the annotation shows the whole raw
    log line, and with it `textFormat` can pull out just the service list.
    """
    return {
        "name": ANNOTATION_NAME,
        "datasource": {"type": "loki", "uid": uid},
        "enable": True,
        "hide": False,
        "iconColor": "purple",
        "target": {"expr": expr, "refId": "DeployAnno", "queryType": "range"},
        "textFormat": "{{services}}",
        # `result` is ok or fail, so a failed deploy never reads as a success.
        "titleFormat": "deploy {{result}}",
    }


def inject(doc: dict, annotation: dict) -> None:
    """Add `annotation` to a dashboard doc.

    Grafana tolerates a missing `annotations` key, but the ConfigMap is easier to diff when
    every board has the same shape, so the container is created when absent.

    Raises:
        ValueError: The board already declares an annotation of that name.
    """
    annotations = doc.setdefault("annotations", {})
    entries = annotations.setdefault("list", [])

    if any(entry.get("name") == annotation["name"] for entry in entries):
        raise ValueError(
            f"the board {doc.get('title')!r} declares its own {annotation['name']!r} "
            "annotation; the render adds it, so delete the committed one"
        )

    entries.append(annotation)


def grafana_deploy_annotated(text: str, uid: str, expr: str) -> str:
    """The dashboard JSON `text` with the deploy-annotation query injected.

    Args:
        text: One board's JSON, as `files/dashboards/` holds it.
        uid: The `loki-homelab` datasource uid Grafana provisions.
        expr: The LogQL query selecting the soak Job's deploy line.

    Returns:
        The board with sorted keys and a two-space indent, ending in one newline. The output is
        a pure function of the input, so an unchanged board renders the same ConfigMap and
        Grafana reloads nothing.

    Raises:
        ValueError: `text` is not a JSON object, or it already declares the annotation.
    """
    doc = json.loads(text)
    if not isinstance(doc, dict):
        raise ValueError(f"a dashboard is a JSON object, got {type(doc).__name__}")
    inject(doc, build_annotation(uid, expr))
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"
