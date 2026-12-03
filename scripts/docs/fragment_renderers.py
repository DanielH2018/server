"""The renderers behind the doc fragments: pure functions from plain values to markdown.

Every function here takes what a reader in `fragment_readers.py` returned — a dict of role
defaults, a tuple of prefixes, an int — and returns the body of one fragment. Nothing here
reads the tree, so a test pins the wording against literals it supplies itself rather than
against whatever the repo happens to hold today.

The provenance header is not a renderer's business: `gen_doc_fragments.header` prepends it,
because the marker names the entry point a reader has to run to regenerate the file.
"""

from dataclasses import dataclass


def _code_list(items: list[str]) -> str:
    return ", ".join(f"`{item}`" for item in items)


def render_longhorn_tiers(d: dict) -> str:
    """Renders the Longhorn backup-tier markdown table fragment.

    Args:
        d: the `longhorn-backup` role's defaults (schedule, retain and arm flags) laid over the k3s
            role's, with the three tier lists resolved by `lib.service_tiers`.
    """
    r2 = list(d["k3s_longhorn_r2_volumes"])
    weekly = list(d["k3s_longhorn_weekly_volumes"])
    nobackup = list(d["k3s_longhorn_nobackup_volumes"])
    minute, hour = str(d["k3s_longhorn_weekly_backup_minute_hour"]).split()
    armed = "armed" if d["k3s_longhorn_backup_armed"] else "**disarmed**"
    lines = [
        "| Tier | Target | Volumes | Schedule (daniel-box, UTC) | Retain |",
        "|---|---|---|---|---|",
        f"| Daily | R2 (`r2`) | {len(r2)} | `{d['k3s_longhorn_backup_cron']}` "
        f"| {d['k3s_longhorn_backup_retain']} |",
        f"| Weekly | B2 (`default`) | {len(weekly)}, one weekday each "
        f"| `{minute} {hour} * * <declared shard>` | {d['k3s_longhorn_weekly_backup_retain']} |",
        f"| None | — | {len(nobackup)} listed, plus the `longhorn-nobackup` StorageClass | — | — |",
        "",
        # "Daily tier", not "Daily-tier": Google.LyHyphens reads any `\w+ly-` as a hyphenated
        # adverb and errors. Vale lints this fragment only on a hand run over the whole tree
        # (prek's `vale` hook regex stops at docs/*.md), so the gate that catches a regression
        # here is review, not CI.
        f"Daily tier volumes (`k3s_longhorn_r2_volumes`): {_code_list(r2)}.",
        "",
        f"B2 backups are {armed} (`k3s_longhorn_backup_armed`); the daily B2 budget is "
        f"{d['k3s_longhorn_daily_backup_budget']} backups (`k3s_longhorn_daily_backup_budget`).",
    ]
    return "\n".join(lines) + "\n"


def render_autodeploy_coverage(
    eligible: list[str], denied: list[str], not_declaring: list[str]
) -> str:
    """Renders the fragment of each k8s role's Renovate automerge stance.

    Args:
        eligible: role names declaring `k8s_autodeploy: true`.
        denied: role names declaring `k8s_autodeploy: false` — the denylist.
        not_declaring: role names declaring no stance.
    """
    lines = [
        "| Renovate automerge stance | Roles |",
        "|---|---|",
        f"| Eligible | {len(eligible)} |",
        f"| Denied | {len(denied)} |",
        f"| Not declaring | {len(not_declaring)} |",
        "",
        f"Denylisted (`k8s_autodeploy: false`): {_code_list(denied)}.",
    ]
    return "\n".join(lines) + "\n"


def render_crowdsec_agent_liveness(period_s: int) -> str:
    """Renders the CrowdSec node-agent's liveness probe interval.

    Args:
        period_s: `periodSeconds` on the node-agent DaemonSet's `cscli lapi status` probe.
    """
    return (
        f"The CrowdSec node-agent's `livenessProbe` runs `cscli lapi status` every "
        f"{period_s}s and restarts the container until registration lands.\n"
    )


def render_etcd_offbox_retention(retention: int) -> str:
    """Renders the off-box etcd snapshot retain count.

    Args:
        retention: `etcd-snapshot-retention` in the k3s-server component's
            `k3s_server_config`, which k3s applies to the S3 copies too.
    """
    return (
        f"{retention} off-box etcd snapshots are retained on R2 "
        "(`etcd-snapshot-retention` in `k3s_server_config`).\n"
    )


def render_traefik_ports(http_port: int, https_port: int) -> str:
    """Renders Traefik's pod-level ports, as opposed to the Service's 80/443.

    Args:
        http_port: `traefik_k8s_http_port`, the container's HTTP containerPort.
        https_port: `traefik_k8s_https_port`, the container's HTTPS containerPort.
    """
    return (
        f"Traefik's containerPorts are `{http_port}` (`traefik_k8s_http_port`) and "
        f"`{https_port}` (`traefik_k8s_https_port`) — a NetworkPolicy naming the Service's "
        f"80/443 admits nothing.\n"
    )


def render_secret_tiers(tier_days: dict, counts: dict[str, int]) -> str:
    """Renders the secret-rotation tier table fragment.

    Args:
        tier_days: tier name to rotation cadence in days, or None for no cadence.
        counts: tier name to registered secret count.
    """
    lines = ["| Tier | Cadence | Registered |", "|---|---|---|"]
    for tier, days in tier_days.items():
        cadence = f"{days} d" if days is not None else "—"
        lines.append(f"| `{tier}` | {cadence} | {counts.get(tier, 0)} |")
    total = sum(counts.values())
    lines += ["", f"{total} secrets are registered."]
    return "\n".join(lines) + "\n"


def render_record_keys(keys: list[str]) -> str:
    """Renders the sentence naming every `source: record` key in the rotation registry.

    Args:
        keys: the record keys, in the order to list them.
    """
    noun = "key" if len(keys) == 1 else "keys"
    return (
        f"The registry marks {len(keys)} {noun} `source: record`: {_code_list(keys)}.\n"
    )


@dataclass(frozen=True)
class DeadmanInputs:
    """The variables `deadman_crons` assembles its rows from.

    Attributes:
        k3s: the `k3s-host-checks` component's defaults.
        pi_peer: the `pi-peer-backup` role's defaults.
        registry: the `registry` role's defaults.
        group_vars: the estate-wide group variables.
        host_timers: the `pi-docker` and `worktree-sweep` components' defaults, merged.
        hosts: each host the weekly reboot pings a slug for.
        docker_hosts: each host whose package lists the `pi-docker` component.
        observability: the `observability` role's defaults.
        sweep_hosts: each host whose package lists the `worktree-sweep` component.
        warehouse_freshness: the cron of Airflow's `warehouse_freshness` DAG.
    """

    k3s: dict
    pi_peer: dict
    registry: dict
    group_vars: dict
    host_timers: dict
    hosts: list[str]
    docker_hosts: list[str]
    observability: dict
    sweep_hosts: list[str]
    warehouse_freshness: str


def deadman_crons(inputs: DeadmanInputs) -> list[tuple[str, str, str]]:
    """(slug, cron, source) per Healthchecks.io slug, assembled from the variables that set it.

    Shared with tests/services/monitor_bridge/test_monitor_bridge_healthchecks_expected.py, which holds
    monitor-bridge's console expectations to these same crons.

    The weekly reboot pings a slug for each of `hosts`, and the Docker prune pings one for
    each of `docker_hosts`, the hosts whose package lists the `pi-docker` component.
    `sweep_hosts` names each host whose package lists the `worktree-sweep` component; each
    pings its own `<host>-worktree-sweep` slug. `warehouse_freshness` is the cron of Airflow's
    `warehouse_freshness` DAG, which pings `airflow-warehouse-fresh`.

    `alertmanager-watchdog` has no cron: Alertmanager re-sends the always-firing Watchdog alert
    every `observability_alertmanager_watchdog_repeat_seconds`. Its cadence is `every <N>s`,
    a form no cron expression takes, so a reader cannot mistake it for one.
    """
    k3s, pi_peer, registry = inputs.k3s, inputs.pi_peer, inputs.registry
    group_vars, host_timers = inputs.group_vars, inputs.host_timers
    observability = inputs.observability
    every_10 = f"{k3s['k3s_longhorn_backup_health_cron_minute']} * * * *"
    rows = [
        (
            "longhorn-backup-health",
            every_10,
            "`k3s_longhorn_backup_health_cron_minute`",
        ),
        (
            "daniel-box-disk-health",
            f"{k3s['k3s_disk_health_cron_minute']} * * * *",
            "`k3s_disk_health_cron_minute`",
        ),
        (
            "etcd-snapshot-offbox",
            f"{k3s['k3s_etcd_s3_cron_minute']} {k3s['k3s_etcd_s3_cron_hour']} * * *",
            "`k3s_etcd_s3_cron_hour` / `_minute`",
        ),
        (
            "pi-peer-backup",
            str(pi_peer["pi_peer_backup_k8s_schedule"]),
            "`pi_peer_backup_k8s_schedule` (a k8s CronJob, not a host cron)",
        ),
        (
            "registry-gc",
            f"{registry['registry_k8s_gc_cron_minute']} {registry['registry_k8s_gc_cron_hour']} "
            f"* * {registry['registry_k8s_gc_cron_weekday']}",
            "`registry_k8s_gc_cron_weekday` / `_hour` / `_minute`",
        ),
        (
            "alertmanager-watchdog",
            f"every {observability['observability_alertmanager_watchdog_repeat_seconds']}s",
            "`observability_alertmanager_watchdog_repeat_seconds`, Alertmanager's Watchdog "
            "repeat, not a cron",
        ),
    ]
    reboot = (
        f"{group_vars['weekly_reboot_minute']} {group_vars['weekly_reboot_hour']} "
        f"* * {group_vars['weekly_reboot_weekday']}"
    )
    rows += [
        (
            f"weekly-reboot-{host}",
            reboot,
            f"`weekly_reboot_weekday` / `_hour` / `_minute`, on {host}",
        )
        for host in inputs.hosts
    ]
    prune = (
        f"{host_timers['docker_prune_cron_minute']} "
        f"{host_timers['docker_prune_cron_hour']} * * *"
    )
    rows += [
        (
            f"{host}-docker-prune",
            prune,
            f"`docker_prune_cron_hour` / `_minute`, on {host}",
        )
        for host in inputs.docker_hosts
    ]
    sweep = (
        f"{host_timers['worktree_sweep_cron_minute']} "
        f"{host_timers['worktree_sweep_cron_hour']} * * "
        f"{host_timers['worktree_sweep_cron_weekday']}"
    )
    rows += [
        (
            f"{host}-worktree-sweep",
            sweep,
            f"`worktree_sweep_cron_weekday` / `_hour` / `_minute`, on {host}",
        )
        for host in inputs.sweep_hosts
    ]
    rows.append(
        (
            "airflow-warehouse-fresh",
            inputs.warehouse_freshness,
            "`HC_SCHEDULE` in Airflow's `homelab_warehouse/freshness.py`, a DAG, not a host cron",
        )
    )
    return rows


def render_deadman_cadences(inputs: DeadmanInputs) -> str:
    """One row per Healthchecks.io slug: the cron that pings it, assembled from its vars."""
    rows = deadman_crons(inputs)
    lines = ["| Check slug | Cron (host clock, UTC) | Set by |", "|---|---|---|"]
    lines += [f"| `{slug}` | `{cron}` | {source} |" for slug, cron, source in rows]
    return "\n".join(lines) + "\n"


def render_fail2ban_jails(jails: list[dict[str, str]]) -> str:
    lines = ["| Jail | Trigger | Ban |", "|---|---|---|"]
    for j in jails:
        lines.append(
            f"| `{j['jail']}` | {j['maxretry']} failures in {j['findtime']} "
            f"(`maxretry {j['maxretry']}`, `findtime {j['findtime']}`) | {j['bantime']} |"
        )
    return "\n".join(lines) + "\n"


def render_lan_addresses(
    ingress_vip: str,
    dns_vip: str,
    wg_port: str,
    pi_wg_port: str,
    lan_subnet: str,
    wg_client_subnet: str,
) -> str:
    """Renders the LAN address table fragment.

    Args:
        ingress_vip: the k3s MetalLB ingress VIP every `.local` service answers on.
        dns_vip: the Pi-hole DNS MetalLB VIP.
        wg_port: the WireGuard UDP port for wg-easy on daniel-box.
        pi_wg_port: the WireGuard UDP port for the Pi's LAN-only wg-easy.
        lan_subnet: the physical LAN subnet.
        wg_client_subnet: wg-easy's own client pool (not an Ansible input; see the
            `wg_client_subnet` comment in estate/vars.yml).
    """
    rows = [
        ("k3s ingress VIP (MetalLB; every `.local` service answers here)", ingress_vip,
         "`k3s_metallb_ingress_vip`"),
        ("Pi-hole DNS VIP (MetalLB)", dns_vip, "`dns_k8s_vip`"),
        ("WireGuard UDP port, wg-easy on daniel-box", f"{wg_port}/udp",
         "`udp_port` on the k8s `wg-easy` entry in `k8s/services.yml`"),
        ("WireGuard UDP port, the Pi's LAN-only wg-easy", f"{pi_wg_port}/udp",
         "`udp_port` on `wg-easy` in `hosts/daniel-pi/vars.yml`"),
        ("Home LAN subnet", lan_subnet, "`lan_subnet`"),
        ("WireGuard client subnet", wg_client_subnet, "`wg_client_subnet`"),
    ]  # fmt: skip
    lines = ["| Address | Value | Set by |", "|---|---|---|"]
    lines += [f"| {what} | `{value}` | {source} |" for what, value, source in rows]
    return "\n".join(lines) + "\n"
