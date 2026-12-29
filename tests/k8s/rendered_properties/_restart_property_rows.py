"""Rendered-manifest property rows about how and when a container restarts.

`test_rendered_properties.py` runs these rows beside its own. The rules for what makes a row are in
its docstring.
"""

import re

from _k8s_render import pod_spec
from _property_table import Property

# zigbee2mqtt 2.14.3 index.js exits on every boot when Z2M_WATCHDOG does not match this.
_Z2M_WATCHDOG_FORMAT = re.compile(r"^\d+(\.\d+)?(,\d+(\.\d+)?)*$")
_LIVENESS_DEFAULT_FAILURE_THRESHOLD = 3


def _z2m_containers(role: str, tpl: str, doc: dict):
    if doc.get("kind") == "Deployment" and doc["metadata"]["name"] == "zigbee2mqtt":
        yield "zigbee2mqtt", pod_spec(doc)["containers"][0]


def _z2m_watchdog_offence(role: str, container: dict) -> str | None:
    env = {e["name"]: e.get("value") for e in container.get("env", [])}
    value = env.get("Z2M_WATCHDOG")
    if value is None:
        return "no Z2M_WATCHDOG, so a coordinator socket reset exits the container"
    if not _Z2M_WATCHDOG_FORMAT.match(value):
        return f"Z2M_WATCHDOG={value!r} is not minutes-CSV, so Z2M exits on every boot"
    probe = container["livenessProbe"]
    window = probe["periodSeconds"] * probe.get(
        "failureThreshold", _LIVENESS_DEFAULT_FAILURE_THRESHOLD
    )
    waited = sum(float(v) * 60 for v in value.split(","))
    if waited < window:
        return None
    return f"Z2M_WATCHDOG waits {waited:g}s, past the {window}s liveness window"


def _z2m_container(watchdog: str | None) -> tuple[str, dict]:
    env = [] if watchdog is None else [{"name": "Z2M_WATCHDOG", "value": watchdog}]
    return "zigbee2mqtt", {"env": env, "livenessProbe": {"periodSeconds": 30}}


def _job_pod_specs(role: str, tpl: str, doc: dict):
    if doc.get("kind") in {"Job", "CronJob"}:
        yield f"{doc['kind']}/{doc['metadata']['name']}", pod_spec(doc)


def _restart_policy_offence(role: str, spec: dict) -> str | None:
    policy = spec.get("restartPolicy")
    if policy == "Never":
        return None
    return f"restartPolicy is {policy!r}, not 'Never'"


# `airflow jobs check` takes about 7 CPU-seconds, so once in 600s it averages near 0.01 of a core.
_AIRFLOW_PROGRAM_MIN_PERIOD_S = 600


def _airflow_program_probes(role: str, tpl: str, doc: dict):
    for container in (pod_spec(doc) or {}).get("containers", []):
        for key in ("livenessProbe", "readinessProbe"):
            probe = container.get(key, {})
            if probe.get("exec", {}).get("command", [None])[0] == "airflow":
                yield f"{container['name']}.{key}", probe


def _airflow_program_offence(role: str, probe: dict) -> str | None:
    period = probe["periodSeconds"]
    if period >= _AIRFLOW_PROGRAM_MIN_PERIOD_S:
        return None
    return f"starts a whole `airflow` program every {period}s"


def _airflow_program_probe(period: int) -> tuple[str, dict]:
    command = ["airflow", "jobs", "check"]
    return "airflow", {"exec": {"command": command}, "periodSeconds": period}


def _airflow_schedulers(role: str, tpl: str, doc: dict):
    if (
        doc.get("kind") == "Deployment"
        and doc["metadata"]["name"] == "airflow-scheduler"
    ):
        yield "airflow-scheduler", pod_spec(doc)["containers"][0]


def _scheduler_liveness_offence(role: str, container: dict) -> str | None:
    env = {e["name"]: e.get("value") for e in container["env"]}
    if env.get("AIRFLOW__SCHEDULER__ENABLE_HEALTH_CHECK") != "True":
        return (
            "the scheduler's health server is off, so its liveness probe has no answer"
        )
    port = int(env["AIRFLOW__SCHEDULER__SCHEDULER_HEALTH_CHECK_SERVER_PORT"])
    asked = container["livenessProbe"].get("httpGet")
    if asked == {"path": "/health", "port": port}:
        return None
    return f"liveness asks {asked}, not /health on the health server's port {port}"


def _scheduler_container(probe: dict, enabled: str = "True") -> tuple[str, dict]:
    env = {
        "AIRFLOW__SCHEDULER__ENABLE_HEALTH_CHECK": enabled,
        "AIRFLOW__SCHEDULER__SCHEDULER_HEALTH_CHECK_SERVER_PORT": "8974",
    }
    return "airflow", {
        "env": [{"name": name, "value": value} for name, value in env.items()],
        "livenessProbe": probe,
    }


def _wg_easy_containers(role: str, tpl: str, doc: dict):
    if doc.get("kind") == "Deployment" and doc["metadata"]["name"] == "wg-easy":
        yield "wg-easy", pod_spec(doc)["containers"][0]


def _wg_easy_probe_offence(role: str, container: dict) -> str | None:
    probe = container.get("livenessProbe", {})
    if probe.get("exec", {}).get("command") != ["wg", "show", "wg0"]:
        return "liveness does not ask for wg0, so a lost tunnel is never restarted"
    if probe.get("timeoutSeconds", 1) < 5:
        return "the exec timeout is under 5s, so a busy node can restart a working VPN"
    if "exec" in container.get("readinessProbe", {}):
        return (
            "readiness runs a command, which can take the admin UI out of its Service"
        )
    return None


def _wg_easy_container(liveness: dict, readiness: dict | None = None):
    ready = readiness or {"tcpSocket": {"port": 51821}}
    return "wg-easy", {"livenessProbe": liveness, "readinessProbe": ready}


_WG_SHOW = {"exec": {"command": ["wg", "show", "wg0"]}}


RESTART_PROPERTIES = (
    Property(
        name="wg-easy-restarts-when-its-tunnel-is-gone",
        reason=(
            "The admin UI keeps answering after wg0 is gone, so only a liveness command that "
            "asks for the interface restarts the VPN. A readiness command would instead hide "
            "the page that holds Restart Interface."
        ),
        select=_wg_easy_containers,
        offence=_wg_easy_probe_offence,
        red=_wg_easy_container({"tcpSocket": {"port": 51821}}),
        green=_wg_easy_container({**_WG_SHOW, "timeoutSeconds": 5}),
        more_red=(
            _wg_easy_container(_WG_SHOW),
            _wg_easy_container({**_WG_SHOW, "timeoutSeconds": 5}, _WG_SHOW),
        ),
        must_find=frozenset({"wg-easy"}),
    ),
    Property(
        name="zigbee2mqtt-restarts-in-process-on-a-coordinator-reset",
        reason=(
            "The SLZB coordinator resets its TCP link (`read ECONNRESET`) and accepts a "
            "reconnect 2 s later; without Z2M's watchdog each reset exits the container (#8322). "
            "Z2M exits on boot for a value outside its minutes-CSV regex, a permanent crash "
            "loop. The frontend stops while the watchdog waits, so delays summing past "
            "liveness periodSeconds x failureThreshold end in a kubelet kill, not a reconnect."
        ),
        select=_z2m_containers,
        offence=_z2m_watchdog_offence,
        red=_z2m_container(None),
        green=_z2m_container("0.05,0.25,0.5"),
        more_red=(_z2m_container("3s,15s"), _z2m_container("1,5")),
        must_find=frozenset({"zigbee2mqtt"}),
    ),
    Property(
        name="job-restart-policy-is-never",
        reason=(
            "observability's homelab:pod_service:info leaves a Job-owned pod outside the "
            "add-on namespaces out of its domain, because under `restartPolicy: Never` the "
            "kubelet never restarts a Job's container in place, so the crash-loop arm has "
            "nothing to read there. `OnFailure` restarts it in place, which would put a "
            "restarting pod outside the workload-service mapping. Keep Never, or add the "
            "Job hop to files/rules/workload-service.yaml first; "
            "k8s/roles/observability/CLAUDE.md, 'A per-workload alert takes its service label', has the reasoning."
        ),
        select=_job_pod_specs,
        offence=_restart_policy_offence,
        red=("configarr", {"restartPolicy": "OnFailure"}),
        green=("configarr", {"restartPolicy": "Never"}),
        # A pod template with no restartPolicy is refused by the API for a Job, but the predicate
        # must not read the gap as Never.
        more_red=(("configarr", {}),),
        # 8 Jobs and CronJobs render. The floor is the count.
        min_matches=8,
        must_find=frozenset({"CronJob/configarr", "CronJob/crowdsec-home-ips"}),
    ),
    Property(
        name="no-probe-starts-an-airflow-program-every-minute",
        reason=(
            "Starting `airflow` imports the whole package, so a probe that runs it each minute "
            "uses about 0.1 of a core, more than the process it checks. Ask a health server, or "
            "probe rarely."
        ),
        select=_airflow_program_probes,
        offence=_airflow_program_offence,
        red=_airflow_program_probe(60),
        green=_airflow_program_probe(900),
        must_find=frozenset({"airflow-dag-processor.livenessProbe"}),
    ),
    Property(
        name="airflow-scheduler-liveness-asks-its-own-health-server",
        reason=(
            "The scheduler serves /health itself and answers 503 on a stale heartbeat. A probe "
            "of another path or port, or with the server off, restarts a healthy scheduler."
        ),
        select=_airflow_schedulers,
        offence=_scheduler_liveness_offence,
        red=_scheduler_container({"httpGet": {"path": "/health", "port": 8080}}),
        green=_scheduler_container({"httpGet": {"path": "/health", "port": 8974}}),
        more_red=(
            _scheduler_container({"exec": {"command": ["airflow", "jobs", "check"]}}),
            _scheduler_container(
                {"httpGet": {"path": "/health", "port": 8974}}, enabled="False"
            ),
        ),
        must_find=frozenset({"airflow-scheduler"}),
    ),
)
