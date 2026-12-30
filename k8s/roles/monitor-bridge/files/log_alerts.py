"""The log-rule alerts `loki-homelab`'s ruler holds firing, for the check exporter to serve.

The ruler sends its alerts to Alertmanager and writes no `ALERTS` series, so without this read
Prometheus holds no history of them. observability's `WarningUnresolved` rule reads that history
to page a log warning that holds for 48 hours. `cli.main()` hands each cycle's answer to
`verdict_export.CheckExposition.set_log_alerts`.

Stdlib only, like every module under files/.
"""

import bridge.common
from bridge.config import Config
from bridge.sources import Sources
from bridge.types import JsonObject, as_object, as_object_list

# A rule's own labels, such as `machine` or `container`, stay out so the series count is bounded.
LABELS = ("alertname", "service", "severity", "shadow")


def _kept(labels: JsonObject) -> tuple[tuple[str, str], ...]:
    """The `LABELS` that `labels` carries, as ordered pairs."""
    return tuple((name, str(labels[name])) for name in LABELS if name in labels)


def firing(cfg: Config, src: Sources) -> list[dict[str, str]]:
    """The label sets of the ruler's firing alerts, each once.

    A failed read logs one line and returns none, so the cycle goes on and the series has a gap.
    """
    try:
        body = as_object(
            src.get_json(cfg.LOKI_URL + "/prometheus/api/v1/alerts"), "ruler response"
        )
        if body.get("status") != "success":
            raise RuntimeError("ruler status=%s" % body.get("status"))
        data = as_object(body.get("data"), "ruler data")
        found = {
            _kept(as_object(alert.get("labels"), "ruler alert labels"))
            for alert in as_object_list(data.get("alerts") or [], "ruler alerts")
            if alert.get("state") == "firing"
        }
    except Exception as e:
        bridge.common.log("log-alerts: read failed: %s" % e)
        return []
    return [dict(pairs) for pairs in sorted(found)]
