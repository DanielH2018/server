"""One row per producer whose NotReporting rules carry its deadline as literals.

The rule files under `k8s/roles/observability/files/rules/` are plain YAML, so each
`<Check>NotReporting` rule names its producer's deadline twice: the `>` threshold of the
stale-file arm and the `[Ns]` window of the absent_over_time arm. A producer moved to a slower
cadence without its rules would page on every healthy gap, and one moved faster would leave the
rules slower than the check. Each row names the rules file, the alert, the
`check` label, where the deadline comes from and which hosts run the producer;
`test_rule_deadline_literals.py` judges every row with one parser.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import checkout_sync
import renovate_dashboard
from _helpers import K8S_ROLES, REPO, load_defaults
from _host_packages import HOSTS, package
from _setup_render import CLAUDE_CODE, render_component_text
from _shell_render import render_shell_script
from docs.fragment_readers import hosts_listing_component
from lib import yaml_fast
from lib.estate import host_vars, shared_vars
from lib.inventory_lists import PI_HOST
from lib.json_types import as_object
from lib.repo_paths import K3S_SERVER
from renderer.renderer_lib import host as host_mode

RULES = K8S_ROLES / "observability" / "files" / "rules"
UNIT_DEADLINE = re.compile(r'write_check_textfile (\S+) \S+ "\$\(date \+%%s\)" (\d+)')
SYSTEMD = "/usr/lib/systemd/system"

# A source reads the deadline the producer of `check` renders, under optional overrides.
Source = Callable[[str, dict | None], int]


def _named(text: str, check: str, where: str) -> None:
    assert check in text, f"{where} no longer names the {check} check"


def shell(component: str, template: str, name: str = "DEADLINE_S", **base) -> Source:
    """`<name>=N` in a component's rendered shell template."""

    def read(check: str, overrides: dict | None = None) -> int:
        body = render_shell_script(
            "components", component, template, {**base, **(overrides or {})}
        )
        _named(body, check, template)
        [deadline] = re.findall(rf"^\s*{name}=(\d+)$", body, re.M)
        return int(deadline)

    return read


def script(path: Path) -> Source:
    """`DEADLINE_S=N` in a script the package ships unrendered."""

    def read(check: str, overrides: dict | None = None) -> int:
        assert not overrides, f"{path.name} renders nothing to override"
        text = path.read_text()
        _named(text, check, path.name)
        [deadline] = re.findall(r"^DEADLINE_S=(\d+)$", text, re.M)
        return int(deadline)

    return read


def unit(component: str, template: str) -> Source:
    """The deadline argument of the unit's `write_check_textfile <check>` line."""

    def read(check: str, overrides: dict | None = None) -> int:
        text = render_component_text(component, template, overrides)
        found = dict(UNIT_DEADLINE.findall(text))
        assert check in found, f"{template} no longer writes the {check} textfile"
        return int(found[check])

    return read


@cache
def _package_file(host: str, path: str) -> str:
    return host_mode.render_host(host).files[path][0].decode()


def packaged_unit(host: str, path: str) -> Source:
    """As `unit`, for a unit read from the host package that ships it."""

    def read(check: str, overrides: dict | None = None) -> int:
        assert not overrides, f"{path} is read from the built package"
        found = dict(UNIT_DEADLINE.findall(_package_file(host, path)))
        assert check in found, f"{path} no longer writes the {check} textfile"
        return int(found[check])

    return read


def config(template: str) -> Source:
    """`deadline_s` in a claude-code JSON config."""

    def read(check: str, overrides: dict | None = None) -> int:
        text = render_component_text("claude-code", template, overrides)
        return json.loads(text)["deadline_s"]

    return read


def checkout_sync_deadline(check: str, overrides: dict | None = None) -> int:
    assert checkout_sync.CHECK == check and not overrides
    return checkout_sync.DEADLINE_S


def renovate_dashboard_deadline(check: str, overrides: dict | None = None) -> int:
    assert check in (renovate_dashboard.RUNNING, renovate_dashboard.LOOKUPS)
    assert not overrides
    return renovate_dashboard.DEADLINE_S


@dataclass(frozen=True)
class Shipping:
    """The hosts whose package ships the systemd unit `unit`."""

    unit: str


@dataclass(frozen=True)
class Armed:
    """The claude-code hosts whose inventory sets every one of `flags`: defaults < group < host."""

    flags: tuple[str, ...]


Hosts = frozenset[str] | Shipping | Armed


def hosts_of(spec: Hosts) -> set[str]:
    """The hosts a row's producer runs on. Read while a test runs, never at collection."""
    if isinstance(spec, Shipping):
        path = f"{SYSTEMD}/{spec.unit}"
        return {h for h in HOSTS if path in package(h).files}
    if isinstance(spec, Armed):
        base = {**load_defaults(CLAUDE_CODE), **shared_vars()}
        found = set()
        for host in hosts_listing_component("claude-code"):
            values = [{**base, **host_vars(host)}[f] for f in spec.flags]
            assert all(isinstance(v, bool) for v in values), (host, spec, values)
            if all(values):
                found.add(host)
        return found
    return set(spec)


@dataclass(frozen=True)
class Row:
    """One producer: its NotReporting alert, the check it writes, its deadline and its hosts.

    `paired` names the alert each host carries beside the NotReporting one. `moved` is a period
    override and the deadline the producer must render under it, which proves the deadline
    follows the period rather than a literal of its own. `guarded` marks a producer whose file
    exists only once a package installs its timer, so its absent arm carries a history guard.
    """

    rules: str
    alert: str
    check: str
    deadline: Source
    hosts: Hosts
    paired: str | None = None
    moved: tuple[dict, int] | None = None
    guarded: bool = False


BOX, SERVER, PI = "daniel-box", "daniel-server", "daniel-pi"
ON_BOX, ON_SERVER, ON_PI = frozenset({BOX}), frozenset({SERVER}), frozenset({PI})
NODES = frozenset({BOX, SERVER})
HOST_CHECKS, OTHER = "host-checks.yaml", "other-setup-checks.yaml"
INITIAL, GITOPS = "initial-setup-checks.yaml", "gitops-checks.yaml"
# The B4 shell producers render the ingress VIP and the domain, which the inventory leaves out.
B4 = {
    "domain": "example.test",
    "k3s_metallb_ingress_vip": "10.0.0.240",
    "sys_user": "ubuntu",
}
PI_SERVICES = {"compose_services": host_vars(PI_HOST)["compose_services"]}
MAINTENANCE = REPO / "hosts/components/host-maintenance/files"
AGENT = "claude_code_agent_user_enabled"


def _claude_timer(name: str, template: str, var: str, moved: int, *flags: str) -> Row:
    """A claude-code unit timer, its period moved to 30 minutes in the shape `var` takes."""
    period = "*/30" if var.endswith("_minute") else "30min"
    check = template.removeprefix("../units/homelab-").removesuffix(".service.j2")
    return Row(
        HOST_CHECKS,
        f"Claude{name}NotReporting",
        check,
        unit("claude-code", template),
        Armed(flags),
        moved=({var: period}, moved),
    )


def _every_30(var: str) -> tuple[dict, int]:
    """A `*/N` cron minute moved to `*/30`, which renders 2 x 1800 + 300."""
    return {var: "*/30"}, 3900


# One row per line rather than ruff's one argument per line, which keeps the table short.
# fmt: off
ROWS = (
    Row(HOST_CHECKS, "DiskHealthNotReporting", "disk-health", shell("k3s-host-checks", "disk-health.sh.j2"),
        ON_BOX, moved=_every_30("k3s_disk_health_cron_minute")),
    Row(HOST_CHECKS, "LonghornBackupHealthNotReporting", "longhorn-backup-health",
        shell("k3s-host-checks", "longhorn-backup-health.sh.j2"), ON_BOX,
        moved=_every_30("k3s_longhorn_backup_health_cron_minute")),
    Row(HOST_CHECKS, "EtcdSnapshotOffboxNotReporting", "etcd-snapshot-offbox",
        shell("k3s-host-checks", "etcd-token-drift.sh.j2"), ON_BOX,
        moved=({"k3s_daily_check_deadline_s": 3600}, 3600)),
    Row(HOST_CHECKS, "ArtifactsSyncNotReporting", "sync-artifacts",
        shell("claude-code", "sync-artifacts.sh.j2", name="deadline_s"), ON_BOX,
        moved=_every_30("claude_code_artifacts_sync_minute")),
    Row(HOST_CHECKS, "OtlpDoorNotReporting", "claude-otel-health",
        shell("claude-code", "claude-otel-health.sh.j2"), ON_BOX,
        moved=_every_30("claude_code_telemetry_health_minute")),
    Row(HOST_CHECKS, "ClaudeGuardrailAuditNotReporting", "claude-guardrail-audit",
        shell("claude-code", "claude-guardrail-audit.sh.j2"), NODES,
        moved=_every_30("claude_code_guardrail_audit_minute")),
    Row(HOST_CHECKS, "ClaudeGuardrailAckNotReporting", "claude-guardrail-ack",
        config("claude-guardrail-ack.json.j2"), NODES,
        moved=_every_30("claude_code_guardrail_ack_minute")),
    Row(HOST_CHECKS, "ClaudeDotfilesMirrorNotReporting", "claude-dotfiles-mirror",
        config("claude-dotfiles-mirror.json.j2"), NODES,
        moved=_every_30("claude_code_dotfiles_mirror_minute")),
    Row(HOST_CHECKS, "ClaudeWeeklySummaryNotReporting", "claude-weekly-summary",
        config("claude-weekly-summary.json.j2"), ON_BOX),
    Row(HOST_CHECKS, "ClaudeUpdateNotReporting", "claude-update",
        script(REPO / "hosts/components/claude-code/files/claude-update.sh"),
        Armed(("claude_code_update_enabled",)), paired="ClaudeUpdateFailed", guarded=True),
    Row(HOST_CHECKS, "CheckoutSyncNotReporting", "checkout-sync", checkout_sync_deadline, NODES),
    _claude_timer("CloneSync", "claude-clone-sync.service.j2", "claude_code_agent_clone_sync_interval", 3900, AGENT),
    _claude_timer("WorktreeSweep", "claude-worktree-sweep.service.j2",
                  "claude_code_agent_worktree_sweep_interval", 7500, AGENT),
    _claude_timer("DotfilesSync", "claude-dotfiles-sync.service.j2", "claude_code_agent_dotfiles_sync_interval",
                  3900, AGENT, "claude_code_agent_dotfiles"),
    _claude_timer("MemorySync", "claude-memory-sync.service.j2", "claude_code_memory_sync_interval", 3900,
                  "claude_code_memory_sync_enabled"),
    _claude_timer("TriagePoll", "claude-triage-poll.service.j2", "claude_code_triage_poll_interval", 4020,
                  "claude_code_triage_enabled"),
    _claude_timer("FanoutLander", "claude-fanout-server-lander.service.j2",
                  "claude_code_fanout_server_lander_interval", 5700, "claude_code_fanout_server_lander_enabled"),
    _claude_timer("PipelineTimeline", "claude-pipeline-timeline.service.j2",
                  "claude_code_pipeline_timeline_interval", 5700, "claude_code_pipeline_timeline_enabled"),
    _claude_timer("ConfigRender", "../units/homelab-claude-config-render.service.j2",
                  "claude_code_dotfiles_mirror_minute", 4500, "claude_code_config_render_enabled"),
    Row(HOST_CHECKS, "AideCheckNotReporting", "aide-check", shell("aide-scan", "aide-check.sh.j2"),
        Shipping("homelab-aide-check.timer")),
    Row(HOST_CHECKS, "RkhunterScanNotReporting", "rkhunter-check", shell("integrity-scans", "rkhunter-check.sh.j2"),
        Shipping("homelab-rkhunter-check.timer")),
    Row(HOST_CHECKS, "AptAutoremoveNotReporting", "apt-autoremove", script(MAINTENANCE / "host-maintenance.sh"),
        Shipping("homelab-apt-autoremove.service"), guarded=True),
    Row(HOST_CHECKS, "DpkgPurgeNotReporting", "dpkg-purge", script(MAINTENANCE / "host-maintenance.sh"),
        Shipping("homelab-dpkg-purge.service"), guarded=True),
    Row(HOST_CHECKS, "FirmwareUpdateNotReporting", "firmware-update", script(MAINTENANCE / "host-maintenance.sh"),
        Shipping("homelab-firmware-update.service"), guarded=True),
    Row(HOST_CHECKS, "SystemdUnitsNotReporting", "systemd-units", script(MAINTENANCE / "systemd-units-check.sh"),
        Shipping("homelab-systemd-units.timer"), paired="SystemdUnitsFailed", guarded=True),
    Row(HOST_CHECKS, "UcfDistNotReporting", "ucf-dist", script(MAINTENANCE / "ucf-dist-check.sh"),
        Shipping("homelab-ucf-dist.timer"), paired="UcfDistPending", guarded=True),
    Row(HOST_CHECKS, "KubeletShutdownLockNotReporting", "kubelet-shutdown-lock",
        script(K3S_SERVER / "files" / "kubelet-shutdown-lock-check.sh"),
        Shipping("homelab-kubelet-shutdown-lock.timer"), paired="KubeletShutdownLockMissing", guarded=True),
    Row(HOST_CHECKS, "WiredGatewayCheckNotReporting", "wired-gateway",
        script(K3S_SERVER / "files" / "wired-gateway-check.sh"),
        Shipping("homelab-wired-gateway.timer"), paired="WiredGatewayUnreachable", guarded=True),
    Row(GITOPS, "GitHubRulesetDriftNotReporting", "github-ruleset-drift",
        shell("github-checks", "github-ruleset-drift.sh.j2"), ON_BOX),
    Row(GITOPS, "GitHubInteractionLimitNotReporting", "github-interaction-limit",
        shell("github-checks", "github-interaction-limit.sh.j2"), ON_BOX),
    Row(GITOPS, "RenovateRunningNotReporting", "renovate-running", renovate_dashboard_deadline, ON_BOX,
        paired="RenovateStopped", guarded=True),
    Row(GITOPS, "RenovateLookupsNotReporting", "renovate-lookups", renovate_dashboard_deadline, ON_BOX,
        paired="RenovateLookupsFailing", guarded=True),
    Row(INITIAL, "DocsRefreshNotReporting", "docs-refresh", shell("docs-refresh", "docs-refresh.sh.j2"), ON_BOX),
    Row(INITIAL, "SecretRotationAuditNotReporting", "secret-rotation-audit",
        shell("secret-rotation", "secret-rotation-audit.sh.j2"), ON_BOX),
    Row(INITIAL, "LokiReadRouteNotReporting", "loki-read-route-health",
        shell("loki-route-witness", "loki-read-route-health.sh.j2"), NODES),
    Row(OTHER, "UpsSecondaryNotReporting", "ups-secondary-health",
        shell("nut-secondary", "ups-secondary-health.sh.j2", **B4), NODES,
        moved=({"nut_host_watchdog_interval_minutes": 30}, 3900)),
    Row(OTHER, "MkvAttachmentRepairNotReporting", "mkv-attachment-repair",
        shell("mkv-attachment-repair", "mkv-attachment-repair-health.sh.j2", **B4), ON_BOX),
    Row(OTHER, "EtcdRestoreDrillNotReporting", "etcd-restore-drill-vm",
        shell("hypervisor", "etcd-restore-drill-vm.sh.j2", **B4), ON_SERVER),
    Row(OTHER, "EtcdRestoreDrillEgressFenceNotReporting", "etcd-restore-drill-egress-fence",
        shell("hypervisor", "etcd-restore-drill-vm.sh.j2", **B4), ON_SERVER),
    Row(OTHER, "EtcdRestoreDrillListOnlyNotReporting", "etcd-restore-drill-list-only",
        packaged_unit(BOX, f"{SYSTEMD}/homelab-etcd-restore-drill.service"), ON_BOX),
    Row(OTHER, "RenovateNotifyNotReporting", "renovate-notify",
        unit("renovate-notify", "homelab-renovate-notify.service.j2"), ON_BOX),
    Row(OTHER, "RenovateAgentNotReporting", "renovate-agent",
        unit("renovate-agent", "homelab-renovate-agent.service.j2"), ON_BOX),
    *(
        Row("pi-checks.yaml", f"{prefix}NotReporting", check,
            shell("pi-heartbeats", f"{check}.sh.j2", **PI_SERVICES), ON_PI)
        for prefix, check in (
            ("PiSdHealth", "pi-sd-health"),
            ("PiRecovery", "pi-recovery-health"),
            ("PiWatchdog", "pi-watchdog-health"),
            ("PiAudit", "pi-audit-health"),
            ("PiJournalWarnings", "pi-journal-warnings-health"),
        )
    ),
    Row("pi-checks.yaml", "PiPowerWakeNotReporting", "pi-power-wake",
        script(REPO / "hosts/components/pi-power-wake/files/pi-power-wake.sh"), ON_PI),
    Row("pi-checks.yaml", "PiWireguardNotReporting", "pi-wireguard",
        script(REPO / "hosts/components/pi-wireguard/pi-wireguard-check"), ON_PI),
)
# fmt: on


@cache
def rule_exprs(rules: str) -> dict[str, tuple[tuple[str, str], ...]]:
    """alert -> (origin, expr) of each alerting rule in one rules file.

    The origin is the first `origin=` label the expression selects, or "" when it selects none.
    """
    doc: dict = as_object(yaml_fast.safe_load((RULES / rules).read_text()), rules)
    found: dict[str, list[tuple[str, str]]] = {}
    for group in doc["groups"]:
        for rule in group["rules"]:
            if "alert" not in rule:
                continue
            origins = re.findall(r'origin="([^"]+)"', rule["expr"])
            found.setdefault(rule["alert"], []).append(
                (origins[0] if origins else "", rule["expr"])
            )
    return {alert: tuple(pairs) for alert, pairs in found.items()}


def retention_s() -> int:
    """Prometheus's time retention, `observability_prometheus_retention`, in seconds."""
    defaults = load_defaults(K8S_ROLES / "observability")
    days = re.fullmatch(r"(\d+)d", defaults["observability_prometheus_retention"])
    assert days, (
        "observability_prometheus_retention is no longer a whole number of days"
    )
    return int(days[1]) * 86400
