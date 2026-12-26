"""Every alert set reaches the routes its expected outcome names: `muted` or `blackhole`.

`test_alertmanager_reboot_mute.py` proves the interval covers the reboot. This module proves
the alerts reach it: it walks the rendered routing tree of `alertmanager.yml` the way
Alertmanager does, children in order, stopping at the first match unless `continue: true`,
and reads each route the walk ends on. Each label set carries one expected outcome:

- `muted` (`PAGING`): every route the set reaches carries the `weekly-reboot` mute. The
  k8s-workloads sets stand for those alerts once they drop `shadow`. M4's
  `IngressProbesMissing` pages from the start, and its two `IngressProbeFailed*` sets since
  its PR 5. M4's `BlackboxExporterDown` and every rule of M6's batch A3 (the scrape-target and
  log-pipeline rules) since A3's Cutover-b. Every rule of M6's batch A4 (the edge rules) since
  A4's Cutover-b, every rule of batch A2 (the container-checks rules) since A2's Cutover-b, and
  every rule of batch A5 (the storage rules) since A5's Cutover-b, and every host rule of batch
  A1 since A1's Cutover-b. `ROUTED` names every rules file whose rules all page this way, with
  its critical alerts, which also mail. `SHADOWED` names the one alert in them that does not.
- `blackhole` (`SHADOW`): every route the set reaches has the `blackhole` receiver. A rule
  that has not cut over to paging carries `shadow="true"`, and this is the proof that
  it pages nobody. M3's two `DiskHealth*` sets move in its PR 5,
  and the two `TextfileCollectorError` sets in M6's batch A1. H3's host-plane rules page from
  the start: each `HostReconcileFailed`, and each `HostUpdateStale` once
  `observability_expected_hosts` lists a host and `host-checks.yaml` carries its rule (H3.9c).
  Each node's `WiredLinkDown` and `WiredGatewayUnreachable` are critical, so they page
  Discord and email.
  M5's four log rules and four ruler-watching alerts page from its PR 4b.
  M6's `HealthGateDrill` (`DRILL`) is critical and carries `drill="true"`, so it must reach
  the blackhole ahead of both critical routes.

One predicate, "blackhole or muted", would pass a meta alert routed to the blackhole, which is
a pager that never pages. Hence one outcome per set, each with a rejecting half. A paging
route stripped of its mute must come back flagged, and so must the `Watchdog` set, whose route
never takes the mute. For `blackhole`, the `IngressProbesMissing` set carries no `shadow`, so
it reaches the paging routes and must come back flagged.

Run: uv run pytest tests/services/alertmanager/test_alertmanager_routing.py
"""

import re

import pytest
from lib import yaml_fast
from lib.json_types import as_object
from _helpers import K8S_ROLES
from _k8s_render import render_role_template

MUTE = "weekly-reboot"
BLACKHOLE = "blackhole"
# Any other matcher operator raises in `_matches` rather than reading as no match.
MATCHER = re.compile(r'^(\w+)(=~|=)"([^"]*)"$')

RULES_DIR = K8S_ROLES / "observability" / "files" / "rules"
INGRESS_RULES = RULES_DIR / "ingress-probes.yaml"
DEPLOY_PIPELINE_RULES = RULES_DIR / "deploy-pipeline.yaml"
LOKI_LOG_RULES = K8S_ROLES / "loki-homelab" / "files" / "rules" / "homelab-logs.yaml"
LOKI_HEALTH_RULES = RULES_DIR / "loki-homelab.yaml"
# No route matches on `service`, so the stand-in cannot move a set.
STAND_IN_SERVICE = "homepage"
CRITICAL_RECEIVERS = ["discord", "email"]
WARNING_RECEIVERS = ["discord-warnings"]

# The one alert of the files below that carries `shadow`. A rule that gains `shadow` leaves
# `PAGING` without failing a set there, so `row_problems` flags every other one.
SHADOWED = "TextfileCollectorError"
# Each rules file whose rules page, with one `critical_names` entry per critical rule.
ROUTED = [
    (
        "bridge-exporter.yaml",
        [
            "B2FreeTierHeadroomLow/b2",
            "B2Unreachable/b2",
            "BridgeCheckStale/monitor-bridge",
            "DiscordDeliveryFailing/discord",
            "DomainRegistrationExpiring/domain",
            "MonitorBridgeDown/monitor-bridge",
            "R2FreeTierHeadroomLow/r2",
            "WANUnreachable/wan",
        ],
    ),
    ("container-checks.yaml", []),
    (
        "edge.yaml",
        [
            "CertExpiringSoon/traefik",
        ],
    ),
    (
        "extra-probes.yaml",
        [
            "ExtraProbeFailedCritical",
        ],
    ),
    (
        "flux.yaml",
        [
            "FluxControllerDown/flux",
            "FluxControllerDown/flux",
        ],
    ),
    (
        "host-checks.yaml",
        [
            "ClaudeTranscriptScanFailed/daniel-box",
            "ClaudeTranscriptScanFailed/daniel-server",
            "HostReconcileFailed/daniel-box",
            "HostReconcileFailed/daniel-pi",
            "HostReconcileFailed/daniel-pi5",
            "HostReconcileFailed/daniel-server",
            "HostUpdateStale/daniel-box",
            "HostUpdateStale/daniel-pi",
            "HostUpdateStale/daniel-pi5",
            "HostUpdateStale/daniel-server",
            "LonghornBackupHealthFailed/daniel-box",
            "LonghornRestoreTestFailed/daniel-box",
            "WiredGatewayUnreachable/daniel-box",
            "WiredGatewayUnreachable/daniel-server",
            "WiredLinkDown/daniel-box",
            "WiredLinkDown/daniel-server",
        ],
    ),
    (
        "hosts.yaml",
        [
            "HostDiskFull/daniel-box",
            "HostDiskFull/daniel-server",
            "UPSBatteryLow/nut-exporter",
            "UPSOnBattery/nut-exporter",
            "UPSReplaceBattery/nut-exporter",
            "UPSRuntimeLow/nut-exporter",
            "UPSSensorAbsent/nut-exporter",
        ],
    ),
    ("log-pipeline.yaml", []),
    (
        "pod-producers.yaml",
        [
            "CrowdSecAppSecVerifyFailed/crowdsec",
            "CrowdSecJobStale/crowdsec",
            "CrowdSecJobsExporterAbsent/crowdsec",
        ],
    ),
    (
        "pods.yaml",
        [
            "AutofixBridgeDown/autofix-bridge",
            "AutofixBridgeStale/autofix-bridge",
        ],
    ),
    ("registry.yaml", []),
    ("scrape-targets.yaml", []),
    (
        "smart.yaml",
        [
            "DriveCriticalWarning/smartctl-exporter",
            "DriveMediaErrors/smartctl-exporter",
            "DriveSmartFailed/smartctl-exporter",
            "DriveSpareLow/smartctl-exporter",
        ],
    ),
    (
        "storage.yaml",
        [
            "EtcdDBNearQuota/etcd",
            "KubeletCSIMountReadOnly/longhorn",
            "LonghornDiskOverSchedulingFloor/longhorn",
            "LonghornSnapshotCapUnmonitored/longhorn",
            "LonghornSnapshotNearCap/longhorn",
            "LonghornVolumeDegraded/longhorn",
            "LonghornVolumesMissing/longhorn",
            "PVCBelowFreeFloor/longhorn",
            "PVCCoverageShortfall/longhorn",
            "PVCFreeFloorUnmonitored/longhorn",
            "PVCFull/longhorn",
        ],
    ),
]


def ingress_set(alert: str) -> dict[str, str]:
    """The labels `alert` reaches Alertmanager with, read from the shipped ingress-probes rule.

    Reading the rule rather than copying it means a rule that gains or drops `shadow`, or
    changes `severity`, moves its set to another route, and its expected outcome fails.
    """
    [rule] = [r for r in rules_of(INGRESS_RULES.name) if r["alert"] == alert]
    return {
        "alertname": alert,
        "service": STAND_IN_SERVICE,
        **rule["labels"],
    }


def deploy_pipeline_set(alert: str) -> dict[str, str]:
    """The labels `alert` reaches Alertmanager with, read from the shipped deploy-pipeline rule.

    Every rule there carries the literal `service="deploy-pipeline"`, so the rule's own labels
    are the whole set, and a changed `severity` or `service` moves it to another route.
    """
    [rule] = [r for r in rules_of(DEPLOY_PIPELINE_RULES.name) if r["alert"] == alert]
    return {"alertname": alert, **rule["labels"]}


def k8s_workloads_set(alert: str) -> dict[str, str]:
    """The labels `alert` reaches Alertmanager with, for a k8s-workloads rule with a literal
    `service`."""
    [rule] = [r for r in rules_of("k8s-workloads.yaml") if r.get("alert") == alert]
    return {"alertname": alert, **rule["labels"]}


def rules_of(name: str) -> list[dict]:
    """The alerting rules of rules file `name`."""
    doc: dict = as_object(yaml_fast.safe_load((RULES_DIR / name).read_text()), name)
    [group] = doc["groups"]
    return [rule for rule in group["rules"] if "alert" in rule]


def rule_sets(name: str, shadow: bool) -> dict[str, dict[str, str]]:
    """The labels each rule of rules file `name` reaches Alertmanager with, keyed
    `<alert>/<service>`, since several rules share an alert name.

    Args:
        name: The rules file under `RULES_DIR`.
        shadow: Whether to return the rules that carry `shadow`, or those that do not.
    """
    return {
        f"{rule['alert']}/{labels['service']}": labels
        for rule in rules_of(name)
        for labels in [
            {"alertname": rule["alert"], "service": STAND_IN_SERVICE, **rule["labels"]}
        ]
        if ("shadow" in rule["labels"]) == shadow
    }


def loki_sets(shadow: bool) -> dict[str, dict[str, str]]:
    """The labels each M5 rule reaches Alertmanager with, keyed by alert name.

    The log rules live in loki-homelab's `homelab-logs.yaml` and the ruler-watching alerts in
    observability's `loki-homelab.yaml`. Every rule carries a literal `service`, so its own
    labels are the whole set, and a changed `shadow` or `severity` moves it to another route.

    Args:
        shadow: Whether to return the rules that carry `shadow`, or those that do not.
    """
    sets = {}
    for path in (LOKI_LOG_RULES, LOKI_HEALTH_RULES):
        doc: dict = as_object(yaml_fast.safe_load(path.read_text()), path.name)
        for group in doc["groups"]:
            for rule in group["rules"]:
                if ("shadow" in rule["labels"]) == shadow:
                    sets[rule["alert"]] = {"alertname": rule["alert"], **rule["labels"]}
    return sets


# The two general check rules, one copy per host and severity.
EXPECTED_CHECKS = {
    f"{rule['alert']}/{'/'.join(rule['labels'].values())}": {
        "alertname": rule["alert"],
        "check": "a-listed-check",
        **rule["labels"],
    }
    for rule in rules_of("expected-checks.yaml")
}


# Each label set and the receivers Alertmanager sends it to.
PAGING = {
    "warning": (
        {
            "alertname": "K8sPodUnschedulable",
            "severity": "warning",
            "service": "valheim",
        },
        WARNING_RECEIVERS,
    ),
    "critical": (
        {
            "alertname": "K8sPodUnschedulable",
            "severity": "critical",
            "service": "valheim",
        },
        ["discord", "email"],
    ),
    # The Sunday reboot takes daniel-server down on purpose, so the mute must hold this one.
    "node-not-ready": (k8s_workloads_set("K8sNodeNotReady"), CRITICAL_RECEIVERS),
    "ingress-probes-missing": (ingress_set("IngressProbesMissing"), WARNING_RECEIVERS),
    "ingress-probe-failed": (ingress_set("IngressProbeFailed"), WARNING_RECEIVERS),
    "ingress-probe-failed-critical": (
        ingress_set("IngressProbeFailedCritical"),
        ["discord", "email"],
    ),
    # Critical, so both channels.
    "blackbox-exporter-down": (
        ingress_set("BlackboxExporterDown"),
        ["discord", "email"],
    ),
    "deploy-hold-active": (deploy_pipeline_set("DeployHoldActive"), WARNING_RECEIVERS),
    "promotion-stalled": (deploy_pipeline_set("PromotionStalled"), WARNING_RECEIVERS),
    "prod-moved-outside-promote": (
        deploy_pipeline_set("ProdMovedOutsidePromote"),
        ["discord", "email"],
    ),
    "deploy-pipeline-exporter-absent": (
        deploy_pipeline_set("DeployPipelineExporterAbsent"),
        WARNING_RECEIVERS,
    ),
    **{
        name: (
            labels,
            CRITICAL_RECEIVERS
            if labels["severity"] == "critical"
            else WARNING_RECEIVERS,
        )
        for name, labels in loki_sets(shadow=False).items()
    },
    **{
        name: (
            labels,
            CRITICAL_RECEIVERS
            if labels["severity"] == "critical"
            else WARNING_RECEIVERS,
        )
        for file, _ in ROUTED
        for name, labels in rule_sets(file, shadow=False).items()
    },
    **{
        name: (
            labels,
            CRITICAL_RECEIVERS
            if labels["severity"] == "critical"
            else WARNING_RECEIVERS,
        )
        for name, labels in EXPECTED_CHECKS.items()
    },
}
DEPLOY_HOLD, _ = PAGING["deploy-hold-active"]
# The shadow sets, as M3's host-checks rules ship them.
SHADOW = {
    **rule_sets("host-checks.yaml", shadow=True),
    **loki_sets(shadow=True),
}
WATCHDOG = {"alertname": "Watchdog", "severity": "info", "service": "observability"}


def rendered_alertmanager() -> dict:
    secret: dict = as_object(
        yaml_fast.safe_load(
            render_role_template("observability", "alertmanager-secret.yaml")
        ),
        "alertmanager-secret.yaml",
    )
    return as_object(
        yaml_fast.safe_load(secret["stringData"]["alertmanager.yml"]),
        "alertmanager.yml",
    )


def route_tree() -> dict:
    return rendered_alertmanager()["route"]


def discord_configs() -> dict[str, dict]:
    """The Discord send of each receiver that has one, keyed by receiver name."""
    return {
        r["name"]: r["discord_configs"][0]
        for r in rendered_alertmanager()["receivers"]
        if "discord_configs" in r
    }


def test_the_discord_receivers_post_the_mention_as_their_content():
    # `homelab.mention`'s renders are held by scripts/validate/notification_renders.py. A mention
    # notifies only from `content`, which no render of the define can show.
    configs = discord_configs()
    assert set(configs) == {"discord", "discord-warnings"}
    for name, config in configs.items():
        assert "homelab.mention" in config.get("content", ""), name


def test_only_a_critical_posts_that_it_cleared():
    configs = discord_configs()
    posted = set()
    for name, (labels, _) in PAGING.items():
        for route in reached(route_tree(), labels):
            if config := configs.get(route["receiver"]):
                cleared = config["send_resolved"]
                assert cleared == (labels["severity"] == "critical"), name
                posted.add(cleared)
    assert posted == {True, False}


def _matches(matcher: str, labels: dict[str, str]) -> bool:
    found = MATCHER.match(matcher)
    if found is None:
        raise AssertionError(f"the walk cannot read matcher {matcher!r}; teach it")
    name, op, value = found.groups()
    if op == "=~":
        return re.fullmatch(value, labels.get(name, "")) is not None
    return labels.get(name, "") == value


def reached_paths(route: dict, labels: dict[str, str]) -> list[list[dict]]:
    """Each chain of routes from `route`, which the caller has already matched, down to a
    route `labels` ends on."""
    found = []
    for child in route.get("routes", []):
        if all(_matches(m, labels) for m in child.get("matchers", [])):
            found.extend([route, *path] for path in reached_paths(child, labels))
            if not child.get("continue", False):
                break
    return found or [[route]]


def reached(route: dict, labels: dict[str, str]) -> list[dict]:
    """The routes `labels` ends on below `route`, which the caller has already matched."""
    return [path[-1] for path in reached_paths(route, labels)]


def inherited(key: str, labels: dict[str, str], tree: dict | None = None) -> list:
    """The `key` setting of each route `labels` ends on in `tree`, the rendered one by
    default: the nearest value on the chain from the root, as Alertmanager inherits it."""
    return [
        next(r[key] for r in reversed(path) if key in r)
        for path in reached_paths(tree or route_tree(), labels)
    ]


def unmuted(labels: dict[str, str], tree: dict | None = None) -> list[str]:
    """The receivers of the routes `labels` reaches in `tree`, the rendered one by default,
    that do not carry the mute."""
    return [
        route["receiver"]
        for route in reached(tree or route_tree(), labels)
        if MUTE not in route.get("mute_time_intervals", [])
    ]


@pytest.mark.parametrize("severity", sorted(PAGING))
def test_every_route_a_paging_alert_reaches_is_muted(severity):
    # fact: k8s/roles/observability/CLAUDE.md#The weekly reboot mutes every paging route, never the Watchdog, and the Pi has an earlier mute
    labels, receivers = PAGING[severity]
    assert [r["receiver"] for r in reached(route_tree(), labels)] == receivers
    assert unmuted(labels) == []


def not_blackholed(labels: dict[str, str], tree: dict | None = None) -> list[str]:
    """The receivers of the routes `labels` reaches in `tree`, the rendered one by default,
    other than the blackhole."""
    return [
        route["receiver"]
        for route in reached(tree or route_tree(), labels)
        if route["receiver"] != BLACKHOLE
    ]


@pytest.mark.parametrize("name", sorted(SHADOW))
def test_every_route_a_shadow_alert_reaches_is_the_blackhole(name):
    labels = SHADOW[name]
    assert [r["receiver"] for r in reached(route_tree(), labels)] == [BLACKHOLE]
    assert not_blackholed(labels) == []


def test_the_general_check_rules_page_for_every_host_and_severity():
    assert {
        (a["alertname"], a["service"], a["severity"]) for a in EXPECTED_CHECKS.values()
    } == {
        (alert, host, severity)
        for alert in ("CheckFailed", "CheckNotReporting")
        for host in ("daniel-box", "daniel-server", "daniel-pi", "daniel-pi5")
        for severity in ("critical", "warning")
    }
    assert EXPECTED_CHECKS.items() <= {k: v for k, (v, _) in PAGING.items()}.items()


def test_a_unit_failure_its_hook_already_paged_reaches_only_the_blackhole():
    # fact: k8s/roles/observability/CLAUDE.md#`HostCheckOverdue` is the backstop, and a new host check needs a `checks:` entry
    failed = {
        "alertname": "SystemdUnitsFailed",
        "severity": "warning",
        "service": "daniel-box",
        "unit": "homelab-builder.service",
    }
    assert not_blackholed({**failed, "paged_by": "homelab-alert"}) == []
    assert not_blackholed(failed) == WARNING_RECEIVERS


def test_a_paging_alert_expected_as_blackhole_is_flagged():
    labels, receivers = PAGING["ingress-probes-missing"]
    assert not_blackholed(labels) == receivers


# Written out rather than read from health-gate-drill.yaml: the drill deletes that rule and keeps
# the route.
DRILL = {
    "alertname": "HealthGateDrill",
    "severity": "critical",
    "drill": "true",
    "service": "littlelink",
}


def test_a_critical_drill_alert_reaches_only_the_blackhole():
    assert [r["receiver"] for r in reached(route_tree(), DRILL)] == [BLACKHOLE]
    assert not_blackholed(DRILL) == []


def test_the_drill_set_without_its_label_pages():
    labels = {k: v for k, v in DRILL.items() if k != "drill"}
    assert not_blackholed(labels) == CRITICAL_RECEIVERS


def test_a_drill_route_behind_the_critical_routes_is_flagged():
    tree = route_tree()
    [drill] = [r for r in tree["routes"] if r.get("matchers") == ['drill="true"']]
    tree["routes"].remove(drill)
    tree["routes"].append(drill)
    assert not_blackholed(DRILL, tree) == CRITICAL_RECEIVERS


def test_every_ingress_rule_has_an_expected_outcome():
    """A rule added to ingress-probes.yaml without a set here would never be routed."""
    covered = {labels["alertname"] for labels in SHADOW.values()}
    covered |= {labels["alertname"] for labels, _ in PAGING.values()}
    assert {rule["alert"] for rule in rules_of(INGRESS_RULES.name)} <= covered


def test_every_deploy_pipeline_rule_has_an_expected_outcome():
    """A rule added to deploy-pipeline.yaml without a set here would never be routed."""
    covered = {labels["alertname"] for labels, _ in PAGING.values()}
    assert {rule["alert"] for rule in rules_of(DEPLOY_PIPELINE_RULES.name)} <= covered


def test_rule_sets_names_every_host_check_rule():
    """Non-vacuity for `rule_sets` over host-checks.yaml: every shadow rule of the group, per host for the rules each
    host carries, and the paging host-plane rules, the AIDE and rkhunter scans' among them."""
    hosts = ("daniel-box", "daniel-server", "daniel-pi", "daniel-pi5")
    assert set(rule_sets("host-checks.yaml", shadow=True)) == {
        f"TextfileCollectorError/{host}" for host in hosts
    }
    # A `warning` posts to Discord alone.
    # Neither Pi schedules an AIDE scan.
    scans = {
        f"{alert}/{host}"
        for alert in ("AideCheckFailed", "RkhunterScanFailed")
        for host in hosts
        if not (alert.startswith("Aide") and host.startswith("daniel-pi"))
    }
    assert (
        set(rule_sets("host-checks.yaml", shadow=False))
        >= {
            f"{alert}/{host}"
            for alert in (
                "HostReconcileFailed",
                "HostRebootOverdue",
                "HostCheckOverdue",
            )
            for host in hosts
        }
        | scans
    )
    for key in scans:
        assert PAGING[key][1] == WARNING_RECEIVERS


def test_loki_sets_name_every_m5_rule():
    """Non-vacuity for `loki_sets`: each paging Loki rule, and the rules that stay shadow."""
    assert set(loki_sets(shadow=False)) == {
        "WorkloadLogErrors",
        "HostLogErrors",
        "HostOutOfMemoryKill",
        "HostFilesystemRemountedReadOnly",
        "LonghornReplicasDisagree",
        "LonghornVolumeDetachedWhileUnmounting",
        "KubernetesPodSessionOpened",
        "KubernetesRbacChangedOutsideFlux",
        "LokiHostLogsSilent",
        "LokiPodLogsSilent",
        "LokiPiLogsSilent",
        "LokiHomelabMetricsMissing",
        "LokiRulerEvaluationFailing",
        "LokiRulerNotEvaluating",
        "LokiRulerNotificationsFailing",
        "CloudflareDdnsDirectUpdateSilent",
        "CloudflareDdnsProxiedUpdateSilent",
        "CloudflareDdnsUpdateFailing",
        "ConfigarrSyncLoggedError",
        "TftAssistantCrawlFailing",
        "KarakeepTaggingFailing",
        "CrowdsecRefreshFailing",
    }
    assert loki_sets(shadow=True) == {}
    assert "LokiHomelabDown" not in loki_sets(shadow=True) | loki_sets(shadow=False)


def test_the_a7_log_rule_pages_to_discord_and_a_shadowed_one_does_not():
    """WorkloadLogErrors is a warning, so it posts to Discord and does not mail. With
    `shadow` back, the walk ends on the blackhole, so the expected receivers no longer match."""
    labels, receivers = PAGING["WorkloadLogErrors"]
    assert (labels["severity"], receivers) == ("warning", WARNING_RECEIVERS)
    assert "WorkloadLogErrors" not in SHADOW
    shadowed = {**labels, "shadow": "true"}
    assert [r["receiver"] for r in reached(route_tree(), shadowed)] == [BLACKHOLE]


def critical_names(rules: list[dict]) -> list[str]:
    """Each critical rule as `<alert>/<service>`, or `<alert>` where its series set the service.

    A repeated name is two rules, so a list and not a set: rules can share both.
    """
    return sorted(
        "/".join([rule["alert"], *filter(None, [rule["labels"].get("service")])])
        for rule in rules
        if rule["labels"]["severity"] == "critical"
    )


def row_problems(rules: list[dict], critical: list[str]) -> list[str]:
    """Why `rules` do not all page, or do not hold a `ROUTED` row's critical rules."""
    paging = [rule for rule in rules if "shadow" not in rule["labels"]]
    got = critical_names(paging)
    problems = [
        f"{rule['alert']} carries shadow, so it pages nobody"
        for rule in rules
        if "shadow" in rule["labels"] and rule["alert"] != SHADOWED
    ]
    if not paging:
        problems.append("no paging rule")
    if got != critical:
        problems.append(f"critical {got}, not {critical}")
    return problems


@pytest.mark.parametrize(("file", "critical"), ROUTED, ids=[r[0] for r in ROUTED])
def test_each_routed_file_pages_and_holds_its_critical_set(file, critical):
    assert row_problems(rules_of(file), critical) == []


def test_a_routed_file_with_no_paging_rule_is_flagged():
    assert row_problems([], []) == ["no paging rule"]


def test_a_routed_rule_that_regains_shadow_is_flagged():
    rules = rules_of("pods.yaml")
    [autofix] = [r for r in rules if r["alert"] == "AutofixBridgeDown"]
    autofix["labels"]["shadow"] = "true"
    assert row_problems(rules, critical_names(rules_of("pods.yaml"))) == [
        "AutofixBridgeDown carries shadow, so it pages nobody",
        "critical ['AutofixBridgeStale/autofix-bridge'], not "
        "['AutofixBridgeDown/autofix-bridge', 'AutofixBridgeStale/autofix-bridge']",
    ]


@pytest.mark.parametrize(
    ("file", "alert"),
    [("hosts.yaml", "HostDiskFull"), ("flux.yaml", "FluxControllerDown")],
)
def test_dropping_one_of_several_critical_rules_of_a_name_is_flagged(file, alert):
    """One rule per host, and two rules that share their service as well."""
    rules = rules_of(file)
    rules.remove(next(r for r in rules if r["alert"] == alert))
    (problem,) = row_problems(rules, dict(ROUTED)[file])
    assert problem.startswith("critical ")


def test_a_storage_rule_that_regains_shadow_is_flagged():
    """The rejecting half: with `shadow` back, the walk ends on the blackhole, so the receivers
    `PAGING` expects for the rule no longer match."""
    labels, receivers = PAGING["PVCFull/longhorn"]
    assert receivers == ["discord", "email"]
    shadowed = {**labels, "shadow": "true"}
    assert [r["receiver"] for r in reached(route_tree(), shadowed)] == [BLACKHOLE]


def test_a_paging_route_without_the_mute_is_flagged():
    tree = route_tree()
    catch_all = tree["routes"][-1]
    assert "matchers" not in catch_all, catch_all
    del catch_all["mute_time_intervals"]
    labels, _ = PAGING["warning"]
    assert unmuted(labels, tree) == WARNING_RECEIVERS


def test_the_watchdog_reaching_an_unmuted_route_is_flagged():
    assert unmuted(WATCHDOG) == ["healthchecks"]


def test_a_matcher_the_walk_cannot_read_is_flagged():
    """Guards the walk's own parser, not the rendered config: a matcher form it cannot read
    must stop the walk rather than skip a route the tests above would then never check."""
    with pytest.raises(AssertionError, match="cannot read"):
        _matches('alertname!~"K8s.*"', {"alertname": "K8sDeploymentZeroAvailable"})
