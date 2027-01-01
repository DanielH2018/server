"""Every alert set reaches the routes its expected outcome names: `muted` or `blackhole`.

`test_alertmanager_reboot_mute.py` proves the interval covers the reboot. This module proves
the alerts reach it: it walks the rendered routing tree of `alertmanager.yml` the way
Alertmanager does, children in order, stopping at the first match unless `continue: true`,
and reads each route the walk ends on. Each label set carries one expected outcome:

- `muted` (`PAGING`): every route the set reaches carries the `weekly-reboot` mute, unless the
  set carries `mute="false"`, which `THROUGH_THE_REBOOT` names. `ROUTED`
  names every rules file whose rules page this way, with its critical alerts, whose receivers
  also mail.
- `blackhole` (`SHADOW`, `DRILL`): neither set pages anybody. `DRILL` must reach the blackhole
  ahead of every critical route.

One predicate, "blackhole or muted", would pass a meta alert routed to the blackhole, which is
a pager that never pages. Hence one outcome per set.

Run: uv run pytest tests/services/alertmanager/test_alertmanager_routing.py
"""

import re

import _host_packages
import pytest
from lib import yaml_fast
from lib.host_alerts import HOST_SERVICE, TARGET_SERVICE, rule_hosts
from validate.validate_lib.host_rules import inventory_hosts, jobs_of
from lib.json_types import as_object
from _helpers import K8S_ROLES
from _k8s_render import render_role_template
from renderer.renderer_lib.host_manifest import UNIT_DIR

MUTE = "weekly-reboot"
BLACKHOLE = "blackhole"
# Criticals on one event, which post when they fire.
THROUGH_THE_REBOOT = {
    "HostAccessRulesChanged",
    "HostLoginWithUnknownKey",
    "KubernetesCredentialTaken",
    "KubernetesPodSessionOpened",
    "KubernetesRbacChangedOutsideFlux",
    "NotesAccessAnswered",
}
# Rules kept on record alone: each carries `shadow` and posts nothing.
ON_RECORD = {"ClaudeCgroupMemoryEvent"}
# Any other matcher operator raises in `_matches` rather than reading as no match.
MATCHER = re.compile(r'^(\w+)(=~|=)"([^"]*)"$')

# Every shipped rules file, for Prometheus and for loki-homelab's ruler, by name.
RULE_FILES = {
    path.name: path
    for role in ("observability", "loki-homelab")
    for path in sorted((K8S_ROLES / role / "files" / "rules").glob("*.yaml"))
}
HOSTS = ("daniel-box", "daniel-server", "daniel-pi0", "daniel-pi5")
# No route matches on `service`, so the stand-in cannot move a set.
STAND_IN_SERVICE = "homepage"
CRITICAL_RECEIVERS = ["critical"]
# A critical on one event, which posts no "cleared".
EVENT_RECEIVERS = ["critical-event"]
WARNING_RECEIVERS = ["warning"]

# Each rules file whose rules page, with one `critical_names` entry per critical rule.
ROUTED = [
    (
        "alerting-meta.yaml",
        [
            "AlertmanagerNotificationsFailing/observability",
            "AlertmanagerNotificationsRateLimited/observability",
            "WarningUnresolved/alert-escalation",
        ],
    ),
    ("arr-apps.yaml", []),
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
    ("deploy-pipeline.yaml", ["ProdMovedOutsidePromote/deploy-pipeline"]),
    (
        "edge.yaml",
        [
            "CertExpiringSoon/traefik",
            "LanCannotReachEdge/traefik",
            "PublicAddressUnreachable/traefik",
        ],
    ),
    (
        "extra-probes.yaml",
        [
            f"ExtraProbeFailedCritical/{TARGET_SERVICE}",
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
            "HostReconcileFailed/daniel-pi0",
            "HostReconcileFailed/daniel-pi5",
            "HostReconcileFailed/daniel-server",
            "HostUpdateStale/daniel-box",
            "HostUpdateStale/daniel-pi0",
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
        "homelab-logs.yaml",
        [
            "AutheliaRepeatedWrongCodes/authelia",
            "HostAccessRulesChanged/{{ $labels.machine }}",
            "HostFilesystemRemountedReadOnly/longhorn",
            "HostLoginWithUnknownKey/{{ $labels.machine }}",
            "KubernetesCredentialTaken/k3s",
            "KubernetesPodSessionOpened/k3s",
            "KubernetesRbacChangedOutsideFlux/k3s",
            "NotesAccessAnswered/vault-mcp",
            "WarningUnresolved/crowdsec",
        ],
    ),
    (
        "hosts.yaml",
        [
            "HostDiskFull/daniel-box",
            "HostDiskFull/daniel-server",
            "HostFilesystemReadOnly/daniel-box",
            "HostFilesystemReadOnly/daniel-server",
            "UPSBatteryLow/nut-exporter",
            "UPSOnBattery/nut-exporter",
            "UPSReplaceBattery/nut-exporter",
            "UPSRuntimeLow/nut-exporter",
            "UPSSensorAbsent/nut-exporter",
        ],
    ),
    (
        "ingress-probes.yaml",
        [
            "BlackboxExporterDown/blackbox-exporter",
            f"IngressProbeFailedCritical/{TARGET_SERVICE}",
        ],
    ),
    (
        "k3s-upgrade.yaml",
        [
            "K3sUpgradeJobFailed/system-upgrade",
        ],
    ),
    # The Sunday reboot takes daniel-server down on purpose, so the mute must hold this one.
    (
        "k8s-workloads.yaml",
        [
            "AutheliaSessionStoreDown/authelia",
            "CrowdSecDown/crowdsec",
            "CrowdSecNotReadByTraefik/crowdsec",
            "K3sServerDown/daniel-box",
            "K8sNodeNotReady/daniel-server",
        ],
    ),
    ("log-pipeline.yaml", []),
    ("loki-homelab.yaml", ["LokiRulerNotificationsFailing/loki-homelab"]),
    (
        "pod-producers.yaml",
        [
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
            "DriveSpareLow/smartctl-exporter",
        ],
    ),
    (
        "storage.yaml",
        [
            "EtcdDBNearQuota/etcd",
            "KubeletCSIMountReadOnly/longhorn",
            "LonghornDiskOverSchedulingFloor/longhorn",
            "LonghornVolumeDegraded/longhorn",
            "LonghornVolumesMissing/longhorn",
            "PVCCoverageShortfall/longhorn",
            "PVCFull/longhorn",
            "PVCInodesFull/longhorn",
        ],
    ),
]


def per_host(rules: list[dict]) -> list[dict]:
    """`rules`, with each rule that takes `service` from `origin` once for each host it reaches."""
    jobs = jobs_of(inventory_hosts())
    found = []
    for rule in rules:
        if rule["labels"].get("service") != HOST_SERVICE:
            found.append(rule)
            continue
        found += [
            {**rule, "labels": {**rule["labels"], "service": host}}
            for host in sorted(rule_hosts(rule["expr"], jobs))
        ]
    return found


def rules_of(name: str) -> list[dict]:
    """The alerting rules of rules file `name`, a host rule once per host."""
    doc: dict = as_object(yaml_fast.safe_load(RULE_FILES[name].read_text()), name)
    [group] = doc["groups"]
    return per_host([rule for rule in group["rules"] if "alert" in rule])


def rule_sets(name: str) -> dict[str, dict[str, str]]:
    """The labels each rule of rules file `name` reaches Alertmanager with, keyed
    `<alert>/<service>`, since several rules share an alert name."""
    return {
        f"{rule['alert']}/{labels['service']}": labels
        for rule in rules_of(name)
        for labels in [
            {"alertname": rule["alert"], "service": STAND_IN_SERVICE, **rule["labels"]}
        ]
    }


# The two general check rules, once per host and severity.
EXPECTED_CHECKS = {
    f"{rule['alert']}/{'/'.join(rule['labels'].values())}": {
        "alertname": rule["alert"],
        "check": "a-listed-check",
        **rule["labels"],
    }
    for rule in rules_of("expected-checks.yaml")
}


WATCHDOG = {"alertname": "Watchdog", "severity": "info", "service": "observability"}
# Each label set and the receivers Alertmanager sends it to. The first two stand for a set that
# no grouping route takes.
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
        CRITICAL_RECEIVERS,
    ),
    **{
        name: (
            labels,
            EVENT_RECEIVERS
            if labels.get("mute") == "false"
            else CRITICAL_RECEIVERS
            if labels["severity"] == "critical"
            else WARNING_RECEIVERS,
        )
        for sets in (
            EXPECTED_CHECKS,
            *(rule_sets(file) for file, _ in ROUTED),
        )
        for name, labels in sets.items()
        if labels != WATCHDOG and "shadow" not in labels
    },
}
DEPLOY_HOLD, _ = PAGING["DeployHoldActive/deploy-pipeline"]
SHADOW = rule_sets("hosts.yaml")["ClaudeCgroupMemoryEvent/daniel-box"]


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
    assert set(configs) == {"critical", "critical-event", "warning"}
    for name, config in configs.items():
        assert "homelab.mention" in config.get("content", ""), name


def test_only_a_lasting_critical_posts_that_it_cleared():
    configs = discord_configs()
    posted = set()
    for name, (labels, _) in PAGING.items():
        for route in reached(route_tree(), labels):
            if config := configs.get(route["receiver"]):
                cleared = config["send_resolved"]
                lasting = labels.get("mute") != "false"
                assert cleared == (labels["severity"] == "critical" and lasting), name
                posted.add(cleared)
    assert posted == {True, False}


def test_the_critical_receivers_mail_and_report_no_resolved_alert():
    emails = {
        r["name"]: [config["send_resolved"] for config in r["email_configs"]]
        for r in rendered_alertmanager()["receivers"]
        if "email_configs" in r
    }
    assert emails == {"critical": [False], "critical-event": [False]}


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
def test_every_route_a_paging_alert_reaches_is_muted_unless_it_opts_out(severity):
    labels, receivers = PAGING[severity]
    assert [r["receiver"] for r in reached(route_tree(), labels)] == receivers
    assert unmuted(labels) == (receivers if labels.get("mute") == "false" else [])


def test_only_the_named_rules_post_through_the_reboot():
    posts = {
        labels["alertname"] for labels, _ in PAGING.values() if unmuted(labels) != []
    }
    assert posts == THROUGH_THE_REBOOT


def not_blackholed(labels: dict[str, str], tree: dict | None = None) -> list[str]:
    """The receivers of the routes `labels` reaches in `tree`, the rendered one by default,
    other than the blackhole."""
    return [
        route["receiver"]
        for route in reached(tree or route_tree(), labels)
        if route["receiver"] != BLACKHOLE
    ]


def test_a_shadow_alert_reaches_only_the_blackhole():
    assert [r["receiver"] for r in reached(route_tree(), SHADOW)] == [BLACKHOLE]
    assert not_blackholed(SHADOW) == []


def test_the_general_check_rules_page_for_every_host_and_severity():
    assert {
        (a["alertname"], a["service"], a["severity"]) for a in EXPECTED_CHECKS.values()
    } == {
        (alert, host, severity)
        for alert in ("CheckFailed", "CheckNotReporting")
        for host in HOSTS
        for severity in ("critical", "warning")
    }
    assert EXPECTED_CHECKS.items() <= {k: v for k, (v, _) in PAGING.items()}.items()


def shipped_jobs() -> dict[str, bool]:
    """Each service a host package ships, and whether it posts from its own homelab-alert@ hook.

    An instanced unit is named by one instance of it, as `SystemdUnitsFailed` names it.
    """
    hook = "\nOnFailure=homelab-alert@%n.service\n"
    jobs: dict[str, bool] = {}
    for host in HOSTS:
        package = _host_packages.package(host)
        for unit in package.units():
            if unit.endswith(".service"):
                text = package.files[str(UNIT_DIR / unit)][0].decode()
                name = unit.replace("@.service", "@1.service")
                jobs[name] = jobs.get(name, False) or hook in text
    return jobs


def test_the_jobs_that_page_from_their_own_hook_reach_only_the_blackhole():
    jobs = shipped_jobs()
    hooked = {job for job, names_hook in jobs.items() if names_hook}
    assert {
        "homelab-builder.service",
        "homelab-renovate-agent.service",
        "homelab-claude-land@1.service",
        "claude-triage@1.service",
    } <= hooked
    failed = {
        "alertname": "SystemdUnitsFailed",
        "severity": "warning",
        "service": "daniel-box",
    }
    blackholed = {job for job in jobs if not not_blackholed({**failed, "unit": job})}
    assert blackholed == hooked
    assert not_blackholed({**failed, "unit": "apt-daily.service"}) == WARNING_RECEIVERS


def test_each_claude_job_that_waits_a_day_is_shipped_and_no_security_job_waits():
    [rule] = [
        r
        for r in rules_of("host-checks.yaml")
        if r["alert"] == "SystemdUnitsFailed" and r["labels"]["service"] == HOSTS[0]
    ]
    [pattern] = re.findall(r'unit=~"([^"]+)"', rule["expr"])
    waiting = {job for job in shipped_jobs() if re.fullmatch(pattern, job)}
    names = set(re.split(r"[|()]", pattern.removesuffix("[.]service")))
    for name in names - {"", "homelab-", "claude-"}:
        assert any(job.endswith(f"{name}.service") for job in waiting), name
    assert not [job for job in waiting if re.search("guardrail|scan|triage", job)]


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


def test_the_named_host_rules_page_on_every_host():
    paging = {
        f"{alert}/{host}"
        for alert in (
            "HostCheckOverdue",
            "HostRebootOverdue",
            "RkhunterScanFailed",
            "TextfileCollectorError",
        )
        for host in HOSTS
    }
    # Neither Pi schedules an AIDE scan.
    paging |= {"AideCheckFailed/daniel-box", "AideCheckFailed/daniel-server"}
    assert paging <= set(PAGING)


def test_every_rules_file_that_holds_an_alert_has_a_row():
    # expected-checks.yaml has no row, because its rules share an alert name and a service across
    # severities: `EXPECTED_CHECKS` keys them apart and the general-check test names them all.
    with_alerts = {name for name in RULE_FILES if rules_of(name)}
    assert with_alerts - {file for file, _ in ROUTED} == {"expected-checks.yaml"}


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
        if "shadow" in rule["labels"] and rule["alert"] not in ON_RECORD
    ]
    if not paging:
        problems.append("no paging rule")
    if got != critical:
        problems.append(f"critical {got}, not {critical}")
    return problems


@pytest.mark.parametrize(("file", "critical"), ROUTED, ids=[r[0] for r in ROUTED])
def test_each_routed_file_pages_and_holds_its_critical_set(file, critical):
    assert row_problems(rules_of(file), critical) == []


def test_a_routed_rule_that_carries_shadow_is_flagged():
    rules = rules_of("pods.yaml")
    [autofix] = [r for r in rules if r["alert"] == "AutofixBridgeDown"]
    autofix["labels"]["shadow"] = "true"
    assert row_problems(rules, critical_names(rules_of("pods.yaml"))) == [
        "AutofixBridgeDown carries shadow, so it pages nobody",
        "critical ['AutofixBridgeStale/autofix-bridge'], not "
        "['AutofixBridgeDown/autofix-bridge', 'AutofixBridgeStale/autofix-bridge']",
    ]


def test_the_watchdog_pings_off_site_through_the_reboot_and_not_once_it_resolves():
    assert unmuted(WATCHDOG) == ["healthchecks"]
    [receiver] = [
        r for r in rendered_alertmanager()["receivers"] if r["name"] == "healthchecks"
    ]
    # A resolved send is one more ping, sent just as Prometheus dies.
    assert [w["send_resolved"] for w in receiver["webhook_configs"]] == [False]
