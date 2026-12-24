"""Containers with no readinessProbe are a decision, not an oversight.

A container with no readinessProbe AND no startupProbe is Ready the instant it starts, so a
Service publishes it before it can serve. That is worth fixing where a Service fronts it — and
actively harmful for a sidecar, because pod Ready is the AND of all containers: giving traefik's
CrowdSec agent a readinessProbe would take every route in the homelab out of service whenever
the agent hiccups. Omitting the probe covers a hiccup only. A container that has exited is not
Ready whatever probes it carries, so a sidecar in restart backoff gates its pod's Service too.

The `startupProbe` half of that first sentence is load-bearing. The kubelet holds a container's Ready condition at its zero value — false — for as long
as its startupProbe runs: `pkg/kubelet/prober/prober_manager.go`, `UpdatePodStatus`, which
`continue`s past the readiness lookup when `isContainerStarted` is false. A container with a
startupProbe and no readinessProbe therefore gates its pod's Ready condition anyway, which is the
exact outcome a sidecar exemption below exists to avoid. `_STARTUP_GATED` records the containers
where that gating is deliberate; any other exemption that grows a startupProbe is flagged.

So this guard does not demand universal coverage. It demands that every container without a
probe is listed below with the reason, which is the decision worth forcing on whoever adds the
next one.

The livenessProbe half is the same census with its own record, `_NO_LIVENESS`. A container with
no livenessProbe is never restarted when it hangs without exiting; readiness only takes it out of
its Service. The two records hold different reasons: one liveness restart takes the pod out of its
Service for seconds, so the "would gate the Service" argument that exempts a sidecar from
readiness does not by itself exempt it from liveness.
"""

from _k8s_render import rendered_docs

_POD_KINDS = {"Deployment", "DaemonSet", "StatefulSet"}

_EXPORTARR = (
    "metrics sidecar; readiness would let a failed scrape gate the app's Service. Its shell loop "
    "keeps the container running through a failed start, and ScrapeTargetDown reports it"
)
_EXPORTARR_LIVENESS = (
    "its shell loop restarts an exporter that exits; a liveness restart for the same failure "
    "would take the app out of its Service, and ScrapeTargetDown reports one that hangs"
)

# (role, container) -> why this container has no readinessProbe.
_NO_READINESS = {
    # A sidecar probe gates the whole pod's Service, since pod Ready is the AND of all containers.
    (
        "traefik",
        "crowdsec-agent",
    ): "sidecar readiness would gate the edge proxy's Service",
    (
        "traefik",
        "access-log-rotate",
    ): "sidecar; a tail/rotate hiccup must never gate the edge proxy's Service",
    ("authelia", "crowdsec-agent"): "same shape as traefik's sidecar; would gate SSO",
    # No Service selects either pod; `airflow jobs check` is their liveness probe.
    (
        "airflow",
        "airflow-scheduler",
    ): "no Service selects it; liveness is `airflow jobs check`",
    (
        "airflow",
        "airflow-dag-processor",
    ): "no Service selects it; liveness is `airflow jobs check`",
    (
        "crowdsec",
        "crowdsec-jobs",
    ): "sidecar running the crowdsec maintenance jobs; a probe would let a job's fault pull the "
    "LAPI out of its Service, so each job pages through its own pod-producers rule instead. Each "
    "job is a child process, so one that fails ends no container, but an OOM kill takes the "
    "scheduler too: crowdsec_k8s_jobs_mem_limit is twice the peak for that reason. A start fails "
    "only on an import or a port bind, which no key, secret or outage changes",
    ("sonarr", "exportarr"): _EXPORTARR,
    ("radarr", "exportarr"): _EXPORTARR,
    ("lidarr", "exportarr"): _EXPORTARR,
    ("prowlarr", "exportarr"): _EXPORTARR,
    (
        "slskd",
        "soularr",
    ): "a poll loop with no port; readiness would gate slskd's Service. The image's run.sh "
    "ignores each run's exit status and sleeps, so a bad key or an absent Lidarr ends no "
    "container",
    (
        "tft-assistant",
        "tft-assistant-crawler",
    ): "a crawl loop with no port; the web container beside it carries the page's probe",
    # A startupProbe already gates Service publication.
    ("valheim", "valheim"): "startupProbe (grep /proc/net/udp+udp6) already gates the "
    "Service; UDP has no LISTEN state so tcpSocket is impossible anyway, and a connect "
    "probe would log a join attempt every cycle",
    # No Service fronts these; a livenessProbe restarts them and an Alertmanager rule pages.
    ("autofix-bridge", "autofix-bridge"): "no Service; liveness plus AutofixBridgeDown",
    ("karakeep", "time-tagger"): "no Service; liveness probe covers a hung worker",
    (
        "monitor-bridge",
        "monitor-bridge",
    ): "no Service; it is itself the monitor, and MonitorBridgeDown watches it",
    (
        "n8n",
        "n8n-runners",
    ): "no Service; task runners are dialled by the broker, not routed",
    ("crowdsec", "crowdsec-agent"): "DaemonSet agent, no Service; liveness covers it",
    (
        "node-exporter",
        "iscsi-sessions",
    ): "textfile-writing sidecar, no server to probe; readiness would let it hold the "
    "exporter out of the Kustomization's wait, and IscsiSessionsNotReporting catches a "
    "loop that stops writing",
    (
        "node-exporter",
        "ghcr-mirror-pull",
    ): "textfile-writing sidecar, no server to probe; readiness would let a broken mirror "
    "hold the exporter out of the Kustomization's wait, and GhcrMirrorPullNotReporting "
    "catches a loop that stops writing",
    (
        "node-exporter",
        "dockerhub-mirror-pull",
    ): "textfile-writing sidecar, no server to probe; readiness would let a broken mirror "
    "hold the exporter out of the Kustomization's wait, and DockerhubMirrorPullNotReporting "
    "catches a loop that stops writing",
    # A rule on the work they report catches running but not doing its job.
    (
        "cloudflare-ddns",
        "cloudflare-ddns",
    ): "CloudflareDdns*UpdateSilent log rules; no server to probe",
    (
        "scrutiny",
        "collector",
    ): "periodic SMART collection; covered by SmartHealthFailing",
    (
        "dri-device-plugin",
        "generic-device-plugin",
    ): "registers a kubelet socket; covered by monitor-bridge's check",
    (
        "vault-mcp",
        "livesync-cli",
    ): "a sync daemon with no endpoint to probe. The Service does route to its pod, and a daemon "
    "that keeps exiting takes the MCP server out of it on purpose: the server would answer from "
    "a stale or part-empty vault and accept writes that reach no device. "
    "K8sContainerCrashLooping reports it",
}


# (role, container) -> why this container has no livenessProbe.
_NO_LIVENESS = {
    ("sonarr", "exportarr"): _EXPORTARR_LIVENESS,
    ("radarr", "exportarr"): _EXPORTARR_LIVENESS,
    ("lidarr", "exportarr"): _EXPORTARR_LIVENESS,
    ("prowlarr", "exportarr"): _EXPORTARR_LIVENESS,
    (
        "traefik",
        "crowdsec-agent",
    ): "its shell loop restarts an agent that exits; `cscli lapi status` tests the engine, so an "
    "engine outage would restart this container and take the edge out of its Service",
    (
        "authelia",
        "crowdsec-agent",
    ): "same shape as traefik's sidecar; an engine outage would take SSO out of its Service",
    (
        "vault-mcp",
        "livesync-cli",
    ): "a sync daemon with no endpoint or status file a probe could read; a crash exits",
    (
        "traefik",
        "access-log-rotate",
    ): "its shell loop restarts the child tail itself; a container restart adds nothing",
    (
        "crowdsec",
        "crowdsec-jobs",
    ): "job scheduler with no server to probe; each job pages through its own "
    "pod-producers rule",
    (
        "slskd",
        "soularr",
    ): "a poll loop with no port, and it writes no heartbeat an exec probe could read",
    (
        "tft-assistant",
        "tft-assistant-crawler",
    ): "a crawl loop with no port; a failed crawl exits the process, and a hung one shows as "
    "the age of the newest match in the page's footer",
    (
        "cloudflare-ddns",
        "cloudflare-ddns",
    ): "periodic worker with no server to probe; CloudflareDdns*UpdateSilent catches a hang",
    (
        "scrutiny",
        "collector",
    ): "periodic SMART collection with no server to probe",
    (
        "dri-device-plugin",
        "generic-device-plugin",
    ): "registers a kubelet socket and serves no HTTP; covered by monitor-bridge's check",
    (
        "node-exporter",
        "iscsi-sessions",
    ): "textfile-writing loop with no server to probe; IscsiSessionsNotReporting catches a "
    "loop that stops writing",
    (
        "node-exporter",
        "ghcr-mirror-pull",
    ): "textfile-writing loop with no server to probe; GhcrMirrorPullNotReporting catches a "
    "loop that stops writing",
    (
        "node-exporter",
        "dockerhub-mirror-pull",
    ): "textfile-writing loop with no server to probe; DockerhubMirrorPullNotReporting "
    "catches a loop that stops writing",
}

# Containers the liveness census must find WITH a probe, so a rename cannot empty it unnoticed.
_LIVENESS_REQUIRED = frozenset(
    {
        ("observability", "prometheus"),
        ("observability", "alertmanager"),
        ("observability", "grafana"),
        ("observability", "loki"),
        ("observability", "tempo"),
    }
)


_STARTUP_GATED = frozenset({("valheim", "valheim")})


def startup_gating_gaps(
    exempt_with_startup: set[tuple[str, str]],
    startup_gated: frozenset[tuple[str, str]],
) -> list[str]:
    """Problems in the `_NO_READINESS` x startupProbe overlap.

    `exempt_with_startup` is every recorded-exempt container that declares a startupProbe. An
    unrecorded one gates its Service despite being exempted on the grounds that it does not; a
    recorded one that lost its probe leaves the record describing a mechanism that is gone.
    """
    problems = []
    for role, name in sorted(exempt_with_startup - startup_gated):
        problems.append(
            f"{role}/{name} is exempt from readiness but declares a startupProbe, so it holds "
            "its pod NotReady while that probe runs. Either the exemption's reason is wrong, "
            "or the gating is deliberate — add it to _STARTUP_GATED"
        )
    for role, name in sorted(startup_gated - exempt_with_startup):
        problems.append(
            f"{role}/{name} is in _STARTUP_GATED but is no longer an exempt container with a "
            "startupProbe — remove it"
        )
    return problems


def _containers():
    for role, _tpl, doc in rendered_docs():
        if doc.get("kind") not in _POD_KINDS:
            continue
        spec = doc["spec"]["template"]["spec"]
        for container in spec.get("containers", []) or []:
            yield role, doc["metadata"]["name"], container


def _unrecorded(probe: str, record: dict) -> list[str]:
    return sorted(
        f"{role}/{workload} container {c['name']}"
        for role, workload, c in _containers()
        if probe not in c and (role, c["name"]) not in record
    )


def _assert_record_is_current(probe: str, record: dict, record_name: str) -> None:
    """A container that gained the probe must leave the record, or the record stops meaning anything."""
    without = {(role, c["name"]) for role, _w, c in _containers() if probe not in c}
    live = {(role, c["name"]) for role, _w, c in _containers()}
    stale = sorted(k for k in record if k in live and k not in without)
    gone = sorted(k for k in record if k not in live)

    assert not stale, f"now has a {probe} — remove from {record_name}: {stale}"
    assert not gone, f"no such container — remove from {record_name}: {gone}"


def test_every_container_without_readiness_is_recorded():
    offenders = _unrecorded("readinessProbe", _NO_READINESS)
    assert not offenders, (
        "these containers have no readinessProbe, so a Service publishes them the instant they "
        "start.\nAdd a probe, or record the reason in _NO_READINESS in this file:\n  "
        + "\n  ".join(offenders)
    )


def test_every_container_without_liveness_is_recorded():
    probed = {
        (role, c["name"]) for role, _w, c in _containers() if "livenessProbe" in c
    }
    assert _LIVENESS_REQUIRED <= probed, (
        f"census lost a container that must keep a livenessProbe: "
        f"{sorted(_LIVENESS_REQUIRED - probed)}"
    )
    offenders = _unrecorded("livenessProbe", _NO_LIVENESS)
    assert not offenders, (
        "these containers have no livenessProbe, so a hang that does not exit is never "
        "restarted.\nAdd a probe, or record the reason in _NO_LIVENESS in this file:\n  "
        + "\n  ".join(offenders)
    )


def test_the_record_has_no_stale_entries():
    _assert_record_is_current("readinessProbe", _NO_READINESS, "_NO_READINESS")


def test_the_liveness_record_has_no_stale_entries():
    _assert_record_is_current("livenessProbe", _NO_LIVENESS, "_NO_LIVENESS")


def test_every_reason_is_substantive():
    thin = sorted(
        k
        for record in (_NO_READINESS, _NO_LIVENESS)
        for k, v in record.items()
        if len(v.strip()) < 20
    )
    assert not thin, f"reason too thin to be a decision: {thin}"


def _exempt_with_startup() -> set[tuple[str, str]]:
    return {
        (role, c["name"])
        for role, _w, c in _containers()
        if "readinessProbe" not in c
        and "startupProbe" in c
        and (role, c["name"]) in _NO_READINESS
    }


def test_no_exemption_gates_its_service_with_an_unrecorded_startupProbe():
    census = _exempt_with_startup()
    assert _STARTUP_GATED <= census, (
        f"census lost a known startup-gated container: {sorted(_STARTUP_GATED - census)}"
    )
    problems = startup_gating_gaps(census, _STARTUP_GATED)
    assert not problems, "\n  ".join(["startupProbe gating is unrecorded:", *problems])


def test_an_unrecorded_startup_gated_exemption_is_flagged():
    """The red half: an exempt container with a startupProbe that the record does not name."""
    problems = startup_gating_gaps({("uptime-kuma", "autokuma")}, _STARTUP_GATED)
    assert any("uptime-kuma/autokuma" in p for p in problems), problems


def test_a_recorded_startup_gated_exemption_is_clean():
    assert startup_gating_gaps(set(_STARTUP_GATED), _STARTUP_GATED) == []


def test_a_startup_gated_entry_that_lost_its_probe_is_flagged():
    """The stale arm's own red half, mirroring `test_the_record_has_no_stale_entries`.

    Without it the `startup_gated - exempt_with_startup` loop is driven by no input in this
    module and is only ever observed passing — the shape the repo has paid for twice.
    """
    problems = startup_gating_gaps(set(), _STARTUP_GATED)
    assert len(problems) == len(_STARTUP_GATED), problems
    assert all("remove it" in p for p in problems), problems
