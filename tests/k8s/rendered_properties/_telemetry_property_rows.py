"""Rendered-manifest property rows over the stack that holds Claude Code's telemetry.

`test_rendered_properties.py` runs these rows beside its own; the rules for what makes a row are
in its docstring.
"""

from lib import yaml_fast
from lib.json_types import as_object

from _k8s_render import pod_spec
from _property_table import Property

_ROLE = "observability"

NODE_STAMP = {"key": "node", "value": "${env:NODE_NAME}", "action": "upsert"}
NODE_NAME_ENV = {
    "name": "NODE_NAME",
    "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}},
}


def _collector_config(role: str, tpl: str, doc: dict):
    if (
        doc.get("kind") == "ConfigMap"
        and doc["metadata"]["name"] == "otel-collector-config"
    ):
        yield (
            "otel-collector-config",
            as_object(yaml_fast.safe_load(doc["data"]["config.yaml"]), "config.yaml"),
        )


def _stamps_node(config: dict, pipeline: str) -> bool:
    processors = config["processors"]
    return any(
        NODE_STAMP in processors[name].get("attributes", [])
        for name in config["service"]["pipelines"][pipeline]["processors"]
    )


def _node_stamp_offence(role: str, config: dict) -> str | None:
    if not _stamps_node(config, "logs"):
        return "the logs pipeline does not stamp `node` from NODE_NAME"
    if _stamps_node(config, "metrics"):
        return "the metrics pipeline stamps `node`, which collides with the scrape's `node`"
    return None


def _config(logs: list[str], metrics: list[str]) -> dict:
    return {
        "processors": {"batch": {}, "resource/node": {"attributes": [NODE_STAMP]}},
        "service": {
            "pipelines": {
                "logs": {"processors": logs},
                "metrics": {"processors": metrics},
            }
        },
    }


def _collector_containers(role: str, tpl: str, doc: dict):
    if doc.get("kind") == "DaemonSet" and doc["metadata"]["name"] == "otel-collector":
        for container in pod_spec(doc)["containers"]:
            yield container["name"], container


def _node_name_env_offence(role: str, container: dict) -> str | None:
    if NODE_NAME_ENV in container.get("env", []):
        return None
    return "no NODE_NAME env from spec.nodeName, so `${env:NODE_NAME}` expands empty"


def _tempo_config(role: str, tpl: str, doc: dict):
    if doc.get("kind") == "ConfigMap" and doc["metadata"]["name"] == "tempo-config":
        yield (
            "tempo-config",
            as_object(yaml_fast.safe_load(doc["data"]["config.yaml"]), "config.yaml"),
        )


def _trace_read_offence(role: str, config: dict) -> str | None:
    trace = config["overrides"]["defaults"]["global"]["max_bytes_per_trace"]
    server = config["server"]
    worker = config["querier"]["frontend_worker"]["grpc_client_config"]
    messages = {
        "server receive": server["grpc_server_max_recv_msg_size"],
        "server send": server["grpc_server_max_send_msg_size"],
        "querier send": worker["max_send_msg_size"],
    }
    small = sorted(name for name, size in messages.items() if size <= trace)
    return f"{small} do not exceed the {trace}-byte trace cap" if small else None


def _tempo(trace: int, receive: int, send: int, querier: int) -> dict:
    return {
        "overrides": {"defaults": {"global": {"max_bytes_per_trace": trace}}},
        "server": {
            "grpc_server_max_recv_msg_size": receive,
            "grpc_server_max_send_msg_size": send,
        },
        "querier": {
            "frontend_worker": {"grpc_client_config": {"max_send_msg_size": querier}}
        },
    }


_STORE_CPU_LIMITS = {"loki": "2", "tempo": "1"}


def _store_containers(role: str, tpl: str, doc: dict):
    name = doc.get("metadata", {}).get("name")
    if role == _ROLE and doc.get("kind") == "Deployment" and name in _STORE_CPU_LIMITS:
        for container in pod_spec(doc)["containers"]:
            yield container["name"], container


def _store_cpu_offence(role: str, container: dict) -> str | None:
    expected = _STORE_CPU_LIMITS[container["name"]]
    actual = container["resources"]["limits"]["cpu"]
    return None if actual == expected else f"CPU limit {actual!r}, not {expected!r}"


def _store(name: str, cpu: str) -> dict:
    return {"name": name, "resources": {"limits": {"cpu": cpu}}}


TELEMETRY_PROPERTIES = (
    Property(
        name="telemetry-loki-has-two-cpus-and-tempo-one",
        reason=(
            "A large query drives Loki into a one-core limit, which throttles it while its "
            "host has room. Tempo does not reach one core."
        ),
        select=_store_containers,
        offence=_store_cpu_offence,
        red=(_ROLE, _store("loki", "1")),
        more_red=((_ROLE, _store("tempo", "2")),),
        green=(_ROLE, _store("loki", "2")),
        must_find=frozenset(_STORE_CPU_LIMITS),
    ),
    Property(
        name="otel-collector-stamps-node-on-logs-only",
        reason=(
            "The Claude Code cost panels read `cost_usd` from Loki's api_request events, and "
            "Loki has no other label naming the host a session ran on, so `Cost by node` "
            "groups by the `node` the collector stamps. Prometheus already sets `node` on the "
            "scraped metrics, and `resource_constant_labels` would turn a metrics "
            "stamp into a second `node` that Prometheus renames `exported_node`."
        ),
        select=_collector_config,
        offence=_node_stamp_offence,
        red=(_ROLE, _config(["batch"], ["batch"])),
        more_red=(
            (_ROLE, _config(["resource/node", "batch"], ["resource/node", "batch"])),
        ),
        green=(_ROLE, _config(["resource/node", "batch"], ["batch"])),
        must_find=frozenset({"otel-collector-config"}),
    ),
    Property(
        name="otel-collector-reads-its-node-name",
        reason=(
            "The collector's `resource/node` processor stamps `${env:NODE_NAME}` on every log "
            "record. The collector expands an unset variable to an empty string, so without "
            "the downward-API env every event groups under an empty node."
        ),
        select=_collector_containers,
        offence=_node_name_env_offence,
        red=(_ROLE, {"name": "otel-collector", "env": []}),
        green=(_ROLE, {"name": "otel-collector", "env": [NODE_NAME_ENV]}),
        must_find=frozenset({"otel-collector"}),
    ),
    Property(
        name="tempo-can-read-back-the-largest-trace-it-stores",
        reason=(
            "Tempo returns a trace in one gRPC message. A message limit at or under "
            "`max_bytes_per_trace` stores a large trace and then answers 500 for it."
        ),
        select=_tempo_config,
        offence=_trace_read_offence,
        red=(_ROLE, _tempo(5, 4, 6, 6)),
        more_red=((_ROLE, _tempo(5, 6, 5, 6)), (_ROLE, _tempo(5, 6, 6, 4))),
        green=(_ROLE, _tempo(5, 6, 6, 6)),
        must_find=frozenset({"tempo-config"}),
    ),
)
