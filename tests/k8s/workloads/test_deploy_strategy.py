"""Every Deployment's update strategy is a decision on the record, not a copied default.

`strategy: Recreate` stops the old pod before starting the new one, so each deploy of that
workload has a hard downtime gap. That is the right call for most of this fleet — sqlite
databases, single-writer TSDBs, a Zigbee radio that accepts one client — and each builder
says so in a comment. A comment is not a gate. The field comes from
`workload.spec_shell` in `scripts/renderer/builders/workload.py`, whose `strategy` argument has
no default, so every Deployment states its choice at the call, and the
`builder-workload-shell-comes-from-workload` census row refuses a hand-written `strategy`. The allowlist below is where the REASON for a Recreate is
recorded, which the call cannot carry.

Every Deployment is either RollingUpdate or an allowlisted Recreate with a reason. A new Recreate
fails until it is added below, which forces the author to state why.

Rendering goes through validate.render_lib.k8s' own machinery (via _k8s_render), so this
cannot drift from what that validator considers a renderable manifest.
"""

from _k8s_render import rendered_docs

# Adding an entry means a deploy of this service has a downtime gap.
_RECREATE = {
    # SQLite / embedded DB / local config store
    (
        "sonarr",
        "sonarr",
    ): "sqlite config DB; two instances would double-run import jobs",
    (
        "radarr",
        "radarr",
    ): "sqlite config DB; two instances would double-run import jobs",
    (
        "lidarr",
        "lidarr",
    ): "sqlite config DB; two instances would double-run import jobs",
    ("maintainerr", "maintainerr"): "sqlite DB on an RWO Longhorn volume",
    ("qui", "qui"): "sqlite DB on an RWO Longhorn volume",
    ("airflow", "airflow-postgres"): "Postgres on an RWO Longhorn volume; one writer",
    ("sports-db", "sports-db"): "Postgres on an RWO Longhorn volume; one writer",
    ("jupyterlab", "jupyterlab"): "scratch notebooks on an RWO Longhorn volume",
    (
        "airflow",
        "airflow-scheduler",
    ): "its init container runs `airflow db migrate`; a second scheduler would run beside the migration",
    (
        "prowlarr",
        "prowlarr",
    ): "sqlite config DB; two instances would double-run RSS syncs",
    ("jellyfin", "jellyfin"): "sqlite library DB",
    ("freshrss", "freshrss"): "sqlite DB plus file-based PHP sessions",
    ("vaultwarden", "vaultwarden"): "sqlite DB on an RWO Longhorn volume",
    ("navidrome", "navidrome"): "sqlite index on an RWO Longhorn volume",
    ("speedtest", "speedtest"): "sqlite results DB",
    (
        "tft-assistant",
        "tft-assistant",
    ): "sqlite match store on an RWO Longhorn volume; two crawlers would share one API key's rate limit",
    ("n8n", "n8n"): "sqlite DB under /home/node/.n8n",
    (
        "home-assistant",
        "home-assistant",
    ): "sqlite recorder plus singleton device connections",
    (
        "authelia",
        "authelia",
    ): "sqlite storage on an RWO Longhorn volume; sessions moved to redis, the PVC did not",
    (
        "authelia",
        "authelia-redis",
    ): "session store on an RWO Longhorn volume; a second pod could not attach it",
    ("crowdsec", "crowdsec"): "sqlite LAPI DB on an RWO volume",
    ("observability", "grafana"): "sqlite DB on a ReadWriteOnce PVC",
    ("karakeep", "karakeep"): "sqlite DB on the data PVC",
    # Single-writer TSDB / index
    (
        "observability",
        "prometheus",
    ): "TSDB holds an exclusive lock on its data directory",
    ("observability", "loki"): "single-writer index on a filesystem store",
    ("observability", "tempo"): "single-writer trace store",
    (
        "observability",
        "alertmanager",
    ): "silences and notification log on a ReadWriteOnce claim; one replica, gossip off",
    ("loki-homelab", "loki-homelab"): "single-writer index on a filesystem store",
    (
        "flux",
        "source-controller",
    ): "upstream's own strategy, kept: it holds the artifact store on an emptyDir and serves it "
    "to kustomize-controller, so two pods would each serve a different store",
    ("karakeep", "karakeep-meilisearch"): "meilisearch holds an exclusive LMDB lock",
    # Single-writer datastore / world save
    ("livesync", "livesync"): "couchdb single-writer data directory",
    (
        "vault-mcp",
        "vault-mcp",
    ): "livesync-cli allows one process per database directory",
    ("mosquitto", "mosquitto"): "single-writer persistence DB",
    ("valheim", "valheim"): "two servers writing one world save is worse than the gap",
    # Node-exclusive hardware or network namespace
    ("nut", "nut"): "raw USB device plus a loopback hostPort, both node-exclusive",
    ("zigbee2mqtt", "zigbee2mqtt"): "the SLZB coordinator accepts exactly one client",
    ("wg-easy", "wg-easy"): "owns a wireguard interface",
    ("qbittorrent", "qbittorrent"): "VPN killswitch iptables live in the pod netns",
    ("slskd", "slskd"): "VPN killswitch iptables live in the pod netns",
    ("zot", "zot"): "hostPort is node-exclusive",
    # In-process state
    (
        "monitor-bridge",
        "monitor-bridge",
    ): "grace-cycle and hysteresis streaks are in-process",
    ("autofix-bridge", "autofix-bridge"): "candidate-grace streaks are in-process",
    ("game-stats", "valheim-stats"): "in-process aggregation state on an RWO PVC",
    # Ingress / DNS topology
    ("traefik", "traefik"): (
        "acme.json is RWO and two Traefiks racing to write it corrupt the account "
        "registration; externalTrafficPolicy: Local plus a MetalLB VIP means a second pod "
        "does not receive traffic anyway"
    ),
    (
        "pihole",
        "pihole",
    ): "owns the LAN DNS VIP; redundancy is a second instance, not a replica",
    (
        "pihole",
        "pihole-2",
    ): "owns the LAN DNS VIP; redundancy is a second instance, not a replica",
    # Workspace
    ("code-server", "code-server"): "live workspace on an RWO PVC",
}


def _deployments():
    for role, tpl, doc in rendered_docs():
        if doc.get("kind") == "Deployment":
            yield role, tpl, doc


def test_every_recreate_deployment_is_allowlisted_with_a_reason():
    offenders = []
    for role, tpl, doc in _deployments():
        strategy = doc.get("spec", {}).get("strategy", {}).get("type")
        if strategy != "Recreate":
            continue
        key = (role, doc["metadata"]["name"])
        if key not in _RECREATE:
            offenders.append(f"{role}/{tpl} ({doc['metadata']['name']})")

    assert not offenders, (
        "strategy: Recreate means every deploy of these workloads has a downtime gap.\n"
        "Add each to _RECREATE in this file with the reason it cannot roll, or convert it:\n  "
        + "\n  ".join(sorted(offenders))
    )


def test_allowlist_has_no_stale_entries():
    """An allowlisted workload that converted must leave the list, or the list stops meaning
    anything."""
    live = {(role, doc["metadata"]["name"]) for role, _tpl, doc in _deployments()}
    recreate = {
        (role, doc["metadata"]["name"])
        for role, _tpl, doc in _deployments()
        if doc.get("spec", {}).get("strategy", {}).get("type") == "Recreate"
    }
    stale = sorted(k for k in _RECREATE if k in live and k not in recreate)
    missing = sorted(k for k in _RECREATE if k not in live)

    assert not stale, f"no longer Recreate — remove from _RECREATE: {stale}"
    assert not missing, f"no such Deployment — remove from _RECREATE: {missing}"
