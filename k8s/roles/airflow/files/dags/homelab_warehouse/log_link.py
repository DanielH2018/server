"""The Grafana Explore link to one task attempt's log lines in loki-homelab.

A task pod is deleted when its task ends, so Airflow's own log view is empty for a finished
task. Each attempt has a pod of its own, so the pod's name selects that attempt's lines.
"""

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from urllib.parse import urlencode

# The pod writes before the task starts and after it ends, and Loki stamps each line itself.
MARGIN = timedelta(minutes=5)


def explore_url(
    env: Mapping[str, str],
    hostname: str | None,
    start: datetime | None,
    end: datetime | None,
) -> str:
    """The Explore URL for the pod `hostname`, from `start` to `end`.

    Args:
      env: The Airflow container's environment, which names Grafana and the namespace.
      hostname: The attempt's `hostname`, which is its pod's name.
      start: When the attempt started.
      end: When it ended, or None while it runs.

    Returns:
      The URL, or "" when `env` names no Grafana or no pod ran the attempt.
    """
    grafana = env.get("GRAFANA_URL")
    uid = env.get("GRAFANA_LOKI_UID")
    if not (grafana and uid and hostname and start):
        return ""
    namespace = env["AIRFLOW__KUBERNETES_EXECUTOR__NAMESPACE"]
    pod = hostname.split(".")[0]
    query = {
        "refId": "A",
        "datasource": {"type": "loki", "uid": uid},
        "expr": f'{{namespace="{namespace}", pod="{pod}"}}',
    }
    pane = {
        "datasource": uid,
        "queries": [query],
        "range": {
            "from": _epoch_ms(start - MARGIN),
            "to": _epoch_ms(end + MARGIN) if end else "now",
        },
    }
    params = {"schemaVersion": 1, "orgId": 1, "panes": json.dumps({"log": pane})}
    return f"{grafana}/explore?{urlencode(params)}"


def _epoch_ms(moment: datetime) -> str:
    return str(int(moment.timestamp() * 1000))
