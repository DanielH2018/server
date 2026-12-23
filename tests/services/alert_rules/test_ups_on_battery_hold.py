"""`UPSOnBattery` pages before the UPS chain powers off the nodes that would send the page.

After `nut_onbatt_shutdown_delay` on battery, NUT powers off both nodes, and Prometheus and
Alertmanager with them. The page leaves after one scrape sees the flag, one rule evaluation reads
it, the rule's `for:` runs out and Alertmanager's `group_wait` passes.

Run: uv run pytest tests/services/alert_rules/test_ups_on_battery_hold.py
"""

from _helpers import K8S_ROLES
from _k8s_render import rendered_role_docs
from lib import prom_duration, yaml_fast
from lib.json_types import as_object

RULES = K8S_ROLES / "observability" / "files" / "rules" / "hosts.yaml"
NUT_DEFAULTS = K8S_ROLES / "nut" / "defaults" / "main.yml"
# Prometheus's own default, for a config that sets none.
DEFAULT_EVALUATION_INTERVAL = "1m"


def seconds(duration: str) -> float:
    value = prom_duration.seconds(duration)
    assert value is not None, f"not a Prometheus duration: {duration!r}"
    return value


def rendered_config(kind: str, name: str, field: str, key: str) -> dict:
    """The YAML document one rendered observability ConfigMap or Secret carries under `key`."""
    [text] = [
        doc[field][key]
        for _role, _template, doc in rendered_role_docs("observability")
        if doc.get("kind") == kind and doc["metadata"]["name"] == name
    ]
    return as_object(yaml_fast.safe_load(text), key)


def scrape_and_evaluation() -> tuple[float, float]:
    """The `nut` job's scrape interval and the rule evaluation interval."""
    config = rendered_config("ConfigMap", "prometheus-config", "data", "prometheus.yml")
    [job] = [j for j in config["scrape_configs"] if j["job_name"] == "nut"]
    return (
        seconds(job.get("scrape_interval", config["global"]["scrape_interval"])),
        seconds(
            config["global"].get("evaluation_interval", DEFAULT_EVALUATION_INTERVAL)
        ),
    )


def group_waits(route: dict) -> list[float]:
    """Every `group_wait` set on `route` or below it."""
    own = [seconds(route["group_wait"])] if "group_wait" in route else []
    return own + [
        wait for child in route.get("routes", []) for wait in group_waits(child)
    ]


def longest_group_wait() -> float:
    config = rendered_config(
        "Secret", "alertmanager-config", "stringData", "alertmanager.yml"
    )
    return max(group_waits(config["route"]))


def on_battery_hold() -> float:
    doc: dict = as_object(yaml_fast.safe_load(RULES.read_text()), RULES.name)
    [group] = doc["groups"]
    [rule] = [r for r in group["rules"] if r["alert"] == "UPSOnBattery"]
    return seconds(rule["for"])


def shutdown_delay() -> int:
    defaults: dict = as_object(
        yaml_fast.safe_load(NUT_DEFAULTS.read_text()), "nut defaults/main.yml"
    )
    return defaults["nut_onbatt_shutdown_delay"]


def pages_before_shutdown(hold: float) -> bool:
    scrape, evaluation = scrape_and_evaluation()
    return scrape + evaluation + hold + longest_group_wait() < shutdown_delay()


def test_the_on_battery_page_leaves_before_the_shutdown():
    assert pages_before_shutdown(on_battery_hold())


def test_a_hold_that_outlasts_the_shutdown_delay_is_flagged():
    assert not pages_before_shutdown(seconds("10m"))
