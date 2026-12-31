"""One-predicate properties of the rendered k8s manifests, one table row each.

A row runs over its `source`, which defaults to `_k8s_render.rendered_docs()`, the deploy's own
render, and `_property_table` supplies the floor, the `subject gone` failure, the allowlist and
the red/green proof for each. A property with one selector and one predicate goes here as a row
rather than in its own file. A row over a second render takes a `source` that renders once per
run and yields one subject per join, as `_prepull_property_rows.py` does. One that needs a long
exemption list keeps a file (`test_container_security_context.py` is the example).

Rows grouped by subject live in the `_*_property_rows.py` files beside this one, and run here
with the rest.

A row's `reason` is the long form a reader needs before changing the property. Keep it as
specific as the file docstring it replaced.

Run: uv run pytest tests/k8s/rendered_properties/test_rendered_properties.py
"""

from dataclasses import replace

import pytest

from _arr_auth_property_rows import ARR_AUTH_PROPERTIES
from _config_property_rows import CONFIG_PROPERTIES
from _edge_property_rows import EDGE_PROPERTIES
from _fence_property_rows import FENCE_PROPERTIES
from _helpers import REPO, rollout_timeout_s
from _image_property_rows import IMAGE_PROPERTIES
from _k8s_render import pod_spec, pod_template
from _memory_property_rows import MEMORY_PROPERTIES
from _monitoring_property_rows import MONITORING_PROPERTIES
from _port_property_rows import PORT_PROPERTIES
from _prepull_property_rows import PREPULL_PROPERTIES
from _property_table import Property, check
from _read_only_path_property_rows import READ_ONLY_PATH_PROPERTIES
from _rbac_property_rows import RBAC_PROPERTIES
from _restart_property_rows import RESTART_PROPERTIES
from _scrape_property_rows import SCRAPE_PROPERTIES
from _security_property_rows import SECURITY_PROPERTIES
from _volume_property_rows import VOLUME_PROPERTIES
from _workload_property_rows import OBSERVABILITY, POD_KINDS, WORKLOAD_PROPERTIES
from renderer.builders import workload

_K8S_ROLES = REPO / "k8s/roles"


def _deployments(role: str, tpl: str, doc: dict):
    if doc.get("kind") == "Deployment":
        yield doc["metadata"]["name"], doc.get("spec", {})


_DEFAULT_DEADLINE_S = 600


def _deadline_offence(role: str, spec: dict) -> str | None:
    budget_s = rollout_timeout_s(_K8S_ROLES / role)
    deadline = spec.get("progressDeadlineSeconds", _DEFAULT_DEADLINE_S)
    if deadline >= budget_s:
        return None
    return (
        f"progressDeadlineSeconds {deadline} is below the {budget_s}s rollout budget, so "
        "`rollout status` fails on ProgressDeadlineExceeded before its own timeout"
    )


def _observability_workloads(role: str, tpl: str, doc: dict):
    if (
        doc.get("kind") in POD_KINDS
        and doc.get("metadata", {}).get("namespace") == OBSERVABILITY
    ):
        yield f"{doc['kind']}/{doc['metadata']['name']}", doc


def _tenancy_offence(role: str, doc: dict) -> str | None:
    if role == OBSERVABILITY:
        return None
    return f"role {role!r} renders a pod into the {OBSERVABILITY!r} namespace"


_PROBE_KEYS = ("readinessProbe", "livenessProbe", "startupProbe")


def _ready_containers(role: str, tpl: str, doc: dict):
    """Each long-running container that has a readinessProbe, as `<role>/<container>`."""
    if doc.get("kind") in {"Deployment", "DaemonSet", "StatefulSet"}:
        for container in pod_spec(doc)["containers"]:
            if "readinessProbe" in container:
                yield f"{role}/{container['name']}", container


def _pod_labels(role: str, tpl: str, doc: dict):
    if doc.get("kind") in {"Deployment", "DaemonSet", "StatefulSet", "CronJob", "Job"}:
        labels = pod_template(doc).get("metadata", {}).get("labels", {})
        yield f"{role}/{doc['metadata']['name']}", labels


def _unread_label_offence(role: str, labels: dict) -> str | None:
    if "netpol-baseline" in labels:
        return "carries netpol-baseline, which no policy selects"
    return None


def _guessed_timing_offence(role: str, container: dict) -> str | None:
    checks = {key: container[key] for key in _PROBE_KEYS if key in container}
    if late := [key for key, p in checks.items() if p.get("initialDelaySeconds")]:
        return f"{', '.join(late)} waits a fixed delay: use workload.probes()"
    if hasty := [key for key, p in checks.items() if "timeoutSeconds" not in p]:
        return f"{', '.join(hasty)} inherits the 1s default timeout"
    return None


def _cronjobs(role: str, tpl: str, doc: dict):
    if doc.get("kind") == "CronJob":
        yield doc["metadata"]["name"], doc["spec"]


def _period_seconds(schedule: str) -> int | None:
    """The seconds between firings for `*/n * * * *`, hourly, daily or weekly; else None."""
    minute, hour, day, month, weekday = schedule.split()
    if (day, month) != ("*", "*"):
        return None
    if hour == "*" and weekday == "*":
        if minute.startswith("*/"):
            return int(minute[2:]) * 60
        return 3600 if minute.isdigit() else None
    if minute.isdigit() and hour.isdigit():
        return 86400 if weekday == "*" else 7 * 86400
    return None


def _ttl_offence(role: str, spec: dict) -> str | None:
    job = spec["jobTemplate"]["spec"]
    ttl = job.get("ttlSecondsAfterFinished")
    if ttl is None:
        return "no ttlSecondsAfterFinished, so a failed run's pod stays Failed indefinitely"
    period = _period_seconds(spec["schedule"])
    if period is not None and int(ttl) < period + int(
        job.get("activeDeadlineSeconds") or 0
    ):
        return f"ttlSecondsAfterFinished {ttl} is under one period plus the deadline"
    return None


def _cj(schedule: str, **job) -> dict:
    return {"schedule": schedule, "jobTemplate": {"spec": job}}


PROPERTIES = (
    (
        Property(
            name="cronjob-finished-jobs-age-out",
            reason=(
                "failedJobsHistoryLimit keeps a failed Job, and its Error pod, until that many "
                "later runs fail, and a TTL added later never reaches a Job already created, so "
                "crowdsec-home-ips-29885805 read Error for 2.5 days. Every CronJob sets "
                "ttlSecondsAfterFinished. It must outlast one period plus the run, because "
                "`probe.py health` and ConfigarrSyncStale judge the newest Job and would find "
                "none. The renderer strips the TTL from a Flux gate Job (cronjob_gate.py)."
            ),
            select=_cronjobs,
            offence=_ttl_offence,
            red=("configarr", _cj("30 4 * * *")),
            green=("configarr", _cj("30 4 * * *", ttlSecondsAfterFinished=172800)),
            # An hourly run whose TTL ends before the next run finishes.
            more_red=(
                (
                    "x",
                    _cj(
                        "17 * * * *",
                        ttlSecondsAfterFinished=3600,
                        activeDeadlineSeconds=300,
                    ),
                ),
            ),
            more_green=(("x", _cj("*/5 * * * *", ttlSecondsAfterFinished=1800)),),
            # 9 CronJobs render. The floor is the count.
            min_matches=9,
            must_find=frozenset(
                {
                    "configarr",
                    "crowdsec-home-ips",
                    "longhorn-reconcile",
                }
            ),
        ),
        Property(
            name="progress-deadline-covers-rollout-budget",
            reason=(
                "Flux waits for the builder's ROLLOUT_TIMEOUT, and its health check "
                "also fails as soon as the Deployment is marked ProgressDeadlineExceeded (progressDeadlineSeconds, "
                "default 600). A pod stuck Pulling makes no progress, so a budget above the deadline "
                "is unreachable: prowlarr's 780s budget for a flaresolverr cold pull holds only "
                "because its templates raise the deadline to match."
            ),
            select=_deployments,
            offence=_deadline_offence,
            # prowlarr's budget is 780s, so the 600s default deadline cannot cover it.
            red=("prowlarr", {}),
            green=("prowlarr", {"progressDeadlineSeconds": 780}),
            min_matches=55,
            # The Deployments whose budget exceeds the default deadline carry the whole census;
            # re-derive the set if `_DEFAULT_DEADLINE_S` or a role's budget moves.
            must_find=frozenset(
                {
                    "prowlarr",
                    "flaresolverr",
                    "valheim",
                    "sonarr",
                    "radarr",
                    "karakeep",
                    "karakeep-chrome",
                    "karakeep-meilisearch",
                }
            ),
        ),
        Property(
            name="observability-namespace-is-sole-tenant",
            reason=(
                "the observability policy in netpol-baseline's builder_lib admits a bare `podSelector: {}` as the "
                "intra-namespace ingress peer, which is sound only while observability is the one "
                "role rendering workloads into that namespace. A second role landing a pod there "
                "gets unrestricted ingress to every fenced pod in it with no policy change of its "
                "own. Give the new workload its own namespace, or replace the bare selector with an "
                "explicit per-workload peer list. docs/adr/background/networkpolicy-default-deny.md, 'Who gets "
                "in', has the rule."
            ),
            select=_observability_workloads,
            offence=_tenancy_offence,
            red=("nut", {}),
            green=(OBSERVABILITY, {}),
            must_find=frozenset({"Deployment/prometheus", "Deployment/grafana"}),
        ),
        Property(
            name="no-pod-carries-the-old-fence-label",
            reason=(
                "The baseline fences every pod without `netpol-baseline-exempt`. A pod labelled "
                "`netpol-baseline: enforced` reads as opted in, so one without it reads as open."
            ),
            select=_pod_labels,
            offence=_unread_label_offence,
            red=("sonarr", {"app": "sonarr", "netpol-baseline": "enforced"}),
            green=("karakeep", {"app": "x", "netpol-baseline-exempt": "true"}),
            must_find=frozenset({"sonarr/sonarr", "crowdsec/crowdsec"}),
            allow={
                key: "the label goes with this pod's next restart, not with one of its own"
                for key in (
                    "home-assistant/home-assistant",
                    "nut/nut",
                    "traefik/traefik",
                    "valheim/valheim",
                )
            },
        ),
        Property(
            name="health-checks-guess-no-start-time",
            reason=(
                "A fixed delay keeps an app that has started out of its Service, and liveness "
                "restarts one that starts later than it. The 1s default timeout restarts a "
                "healthy app on a busy node. workload.probes() sets a startup check and the "
                "timeouts."
            ),
            select=_ready_containers,
            offence=_guessed_timing_offence,
            red=(
                "jellyfin",
                {"readinessProbe": {"initialDelaySeconds": 15, "timeoutSeconds": 5}},
            ),
            more_red=(("jellyfin", {"readinessProbe": {"periodSeconds": 10}}),),
            green=("jellyfin", workload.probes({"tcpSocket": {"port": 80}})),
            must_find=frozenset({"jellyfin/jellyfin", "authelia/authelia"}),
            allow={
                "coredns/coredns": "k3s's own values, taken over as they are",
                "flux/manager": "Flux's own manifests",
                "home-assistant/home-assistant": "it answers minutes before it has loaded",
                "node-exporter/node-exporter": "doc_values_lib reads its timing by regex",
                "nut/nut": "a restart leaves the UPS unwatched for a minute",
                "traefik/traefik": "it has a startup check, and a restart drops every route",
            },
        ),
    )
    + CONFIG_PROPERTIES
    + ARR_AUTH_PROPERTIES
    + WORKLOAD_PROPERTIES
    + IMAGE_PROPERTIES
    + SCRAPE_PROPERTIES
    + FENCE_PROPERTIES
    + EDGE_PROPERTIES
    + MONITORING_PROPERTIES
    + PORT_PROPERTIES
    + RBAC_PROPERTIES
    + VOLUME_PROPERTIES
    + READ_ONLY_PATH_PROPERTIES
    + MEMORY_PROPERTIES
    + RESTART_PROPERTIES
    + PREPULL_PROPERTIES
    + SECURITY_PROPERTIES
)

_IDS = [p.name for p in PROPERTIES]


@pytest.mark.parametrize("prop", PROPERTIES, ids=_IDS)
def test_property_holds_on_the_render(prop: Property):
    problems = check(prop)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("prop", PROPERTIES, ids=_IDS)
def test_property_red_fixtures_are_flagged(prop: Property):
    passed = [
        i
        for i, red in enumerate((prop.red, *prop.more_red))
        if prop.offence(*red) is None
    ]
    assert not passed, f"red fixture(s) {passed} pass the predicate (0 is `red`)"


@pytest.mark.parametrize("prop", PROPERTIES, ids=_IDS)
def test_property_green_fixtures_are_clean(prop: Property):
    flagged = {
        i: reason
        for i, green in enumerate((prop.green, *prop.more_green))
        if (reason := prop.offence(*green)) is not None
    }
    assert not flagged, f"green fixture(s) flagged (0 is `green`): {flagged}"


def _toy(**overrides) -> Property:
    """A row selecting ConfigMaps whose `data.ok` must be "yes"."""

    def select(role, tpl, doc):
        if doc.get("kind") == "ConfigMap":
            yield doc["metadata"]["name"], doc

    def offence(role, doc):
        return None if doc["data"]["ok"] == "yes" else "not ok"

    toy = Property(
        name="toy",
        reason="toy",
        select=select,
        offence=offence,
        red=("r", {"data": {"ok": "no"}}),
        green=("r", {"data": {"ok": "yes"}}),
    )
    return replace(toy, **overrides)


def _cm(name: str, ok: str) -> tuple[str, str, dict]:
    return (
        "r",
        "t.yaml.j2",
        {"kind": "ConfigMap", "metadata": {"name": name}, "data": {"ok": ok}},
    )


def test_check_is_flagged_when_a_match_offends():
    problems = check(_toy(), [_cm("a", "yes"), _cm("b", "no")])
    assert any("[b]: not ok" in p for p in problems), problems


def test_check_is_flagged_when_the_subject_is_gone():
    problems = check(
        _toy(), [("r", "t.yaml.j2", {"kind": "Secret", "metadata": {"name": "a"}})]
    )
    assert problems == [
        "toy: subject gone: delete this row (the selector matched nothing)"
    ]


def test_check_is_flagged_below_the_floor_or_missing_a_named_member():
    problems = check(_toy(min_matches=2, must_find=frozenset({"z"})), [_cm("a", "yes")])
    assert any("floor is 2" in p for p in problems), problems
    assert any("never matched ['z']" in p for p in problems), problems


def test_check_is_clean_on_an_allowed_offender_and_flags_a_stale_allow_entry():
    allowed = _toy(allow={"b": "known exception"})
    assert check(allowed, [_cm("a", "yes"), _cm("b", "no")]) == []
    problems = check(allowed, [_cm("a", "yes"), _cm("b", "yes")])
    assert any("allow entry 'b' is stale" in p for p in problems), problems
