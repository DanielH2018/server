# Server Homelab

A **k3s** homelab managed as infrastructure-as-code: **Flux** applies the cluster from git,
and each host installs a signed **Debian package** built from the repo. Services are fronted by **Traefik** with **Authelia** SSO,
secrets encrypted with **SOPS/age**, storage on **Longhorn**, and reverse-proxied behind
**Cloudflare**.

<!-- The exact count is whatever `containers_list` says in k8s/services.yml — don't
     restate a precise number here or in CLAUDE.md; two hand-maintained copies drift apart
     (they read 44 and 49 while the real total was 52). -->

```bash
grep -c '^  - name:' k8s/services.yml   # the actual tally
```

> Day-to-day conventions and the agent contract live in [`CLAUDE.md`](CLAUDE.md). Most
> directories and many roles have their own `CLAUDE.md` with role-specific notes.

The migration from Docker Compose to k3s completed on **2026-08-14**, when Docker was
uninstalled from `daniel-server`. The slice-by-slice record is in
[`docs/archive/k3s-migration/`](docs/archive/k3s-migration/) — those documents are historical and describe
work already executed.

## Hosts

| Host | Role | Notes |
|------|------|-------|
| `daniel-box` | k3s server (control plane) | Runs the control plane and every service pinned to it. The rest are spread over both big nodes. Traefik edge, Authelia SSO + OIDC issuer, Pi-hole DNS, Longhorn storage, CrowdSec. Internet-exposed via Cloudflare, and the **public WireGuard endpoint** (wg-easy, 51820/udp — the router forward moved here). `homelab-checkout-sync` keeps its primary checkout at `origin/master`. |
| `daniel-server` | k3s agent node | Intel XE iGPU, LVM storage, UPS hardware + the NUT shutdown chain. |
| `daniel-pi0` | Raspberry Pi, outside the cluster | **LAN-only** except one port: the router forwards 51822/udp to its backup WireGuard, a host service. Never on the tunnel. It runs host services and no containers. |
| `daniel-pi5` | k3s agent node, Raspberry Pi 5 | Tainted `homelab/host=daniel-pi5:NoSchedule`, so it runs only second copies of services that tolerate the taint. Longhorn and the DaemonSets stay off it. |

## Repository layout

```
k8s/              # Render inputs for the k8s workloads   ← EDIT HERE
  roles/              # One role per k8s workload (manifests rendered from templates)
  services.yml        # One entry per k8s deploy tag
  vars.yml            # The cluster's facts: CIDRs, VIPs, namespaces
  templates/          # Shared Jinja partials the k8s roles include
estate/           # vars.yml: facts every plane reads (domain, subnets, CI contexts)
secrets/          # One SOPS-encrypted file per secret, the list of public keys and the rotation register
tests/            # Tests over the roles, their renders and the deploy path
hosts/            # Host packages and the setup plane each one ships
  components/         # Units, timers and scripts a host package installs
  vars.yml            # Defaults every host shares
  daniel-box/ …       # One package.yml and vars.yml per host
  packages/           # Packages shared across hosts
  lib/                # The updater, reconcile and checkout-sync helpers
  bootstrap-host.sh   # One-time bring-up of a new host
scripts/          # Renderer, landing, diagnostics and docs generators
  renderer/template_filters/  # This repo's own Jinja filters (toposort.py)
evals/            # Eval cases for the repo's skills and agents, run by hand
docs/             # Runbooks, design specs, security notes
  reference/          # Generated reference pages; never hand-edited
  archive/            # Superseded planning docs (incl. the Docker → k3s migration)
```

## Ingress and segmentation

Traefik is the single ingress on `daniel-box`, routing to workloads via Traefik
`IngressRoute` CRDs; Authelia gates protected routes via forward-auth middleware and issues
OIDC tokens for apps that speak it. Cloudflare proxies the public hostnames. `*.local.<domain>`
names answer the cluster's private ingress address and are not exposed: Pi-hole answers them for
the servers, and a DNS-only public record answers them for devices that use the provider's DNS,
such as phones.

```mermaid
flowchart TD
    net[Internet] --> cf[Cloudflare DNS + proxy]
    cf --> traefik[Traefik ingress — daniel-box]
    traefik -. forward-auth .-> authelia[Authelia SSO + 2FA + OIDC]

    subgraph cluster["k3s cluster (daniel-box server, daniel-server and daniel-pi5 agents)"]
      traefik
      authelia
      crowdsec[CrowdSec engine]
      apps["apps · pihole · n8n · code-server · karakeep · freshrss · livesync · wg-easy"]
      media["media · jellyfin · arr-stack · qbittorrent"]
      monitoring["monitoring · prometheus · grafana · loki"]
      longhorn[(Longhorn PVs)]
    end

    traefik --> apps
    traefik --> media
    traefik --> monitoring
    apps --- longhorn
    media --- longhorn
    monitoring --- longhorn

    subgraph pi["daniel-pi0 — host services, LAN-only"]
      wg[backup WireGuard] --- logs[log forwarder]
    end
```

A default rule (`baseline-ingress`) closes incoming traffic. A pod in `homelab` accepts only
Traefik, Prometheus and the nodes, plus the callers its own rule names. Five workloads
(`flaresolverr`, `headlamp`, `n8n`, `zot`, `karakeep-chrome`) are exempt, because each carries a
full rule of its own. Outgoing traffic is open unless a role closes it. kube-router enforces both
**ingress** and **egress** rules. An egress rule does not cover the first seconds of a pod's life
(ADR-0009).

## How deploys work

A k3s workload deploys through `promote` and Flux once its PR merges. No script deploys a
workload by hand.

- **The render** — `homelab_render.py` orders `k8s/roles/<name>` with `build_k8s_dep_map` /
  `toposort_containers` (`scripts/renderer/template_filters/toposort.py`, property-tested in
  `scripts/renderer/tests/manifests/test_toposort_properties.py`). A role rendering a Traefik
  CRD gets an edge onto `traefik`, which installs the CRDs every later `IngressRoute` depends on; a gated entry (`scripts/lib/container_entry.py:gated`) gets one onto
  `authelia`, which creates the middleware other routes reference. Both are derived from the
  role's own templates/entry, not hand-listed; an edge no template carries (crowdsec before
  traefik, for the LAPI machine credential) is declared as `depends_on:` on the entry instead.
  List order in `k8s/services.yml` is only the sort's tiebreak.

No playbook brings a host up. `hosts/bootstrap-host.sh` does, and `docs/deploy/host-packages.md`
(*Rebuilding daniel-box*, *Rebuilding daniel-server*) and `docs/recovery/break-glass.md` (the Pi runbook)
order the steps. A host's setup plane ships in its host package. The manual post-deploy setup
that no package can do is verified by
`uv run python scripts/diagnostics/postflight.py`.

## Cross-cutting systems

- **Secrets** — one file per secret under `secrets/values/`, encrypted with SOPS + age to the
  machines that read it. Flux decrypts the cluster's, and each host decrypts its own. Set one
  with `uv run python scripts/secrets_mgmt/secret.py set <name>`. **Never commit plaintext
  secrets** — gitleaks runs pre-commit. The recovery age key is backed up out-of-band (single
  point of recovery).
- **Observability** — the Prometheus / Grafana / Loki / Tempo stack runs in-cluster from
  `k8s/roles/observability/`, alongside `k8s/roles/loki-homelab/` (Loki + an Alloy
  DaemonSet) for homelab logs. Prometheus scrapes node-exporter / cAdvisor / Traefik /
  CrowdSec. Grafana dashboards stay provisioned as code from
  [`k8s/roles/observability/files/dashboards/`](k8s/roles/observability/files/dashboards/) — that
  tree is the single source of truth and is mounted into the cluster Grafana. The
  `observability` entry in `k8s/services.yml` deploys the role.
  `monitor-bridge` exports Prometheus/Longhorn signals (backup freshness, disk, memory) as
  gauges that page through Alertmanager.
- **Backups** — Longhorn takes scheduled volume backups: daily to **Cloudflare R2** for the few
  volumes that matter most, and weekly to **Backblaze B2** for the others that are backed up.
  The per-volume tier (daily / weekly / no-backup) and its rationale are in
  [`docs/adr/background/longhorn-backup-tiering.md`](docs/adr/background/longhorn-backup-tiering.md). Recovery procedure:
  [`docs/recovery/longhorn-disaster-recovery.md`](docs/recovery/longhorn-disaster-recovery.md). The Pi holds
  no data that needs a backup. **Kopia is retired** (2026-08-13; repo deleted
  2026-08-14) — [`docs/archive/kopia-disaster-recovery.md`](docs/archive/kopia-disaster-recovery.md) is kept
  only as history.
- **Updates** — **Renovate** opens PRs for version-pinned images and the pinned `prek.toml`
  hook revisions (see [`renovate.json`](renovate.json)); it requires installing the Renovate
  GitHub App on the repo once. Watchtower was retired with the migration — image updates are
  PR-driven, not automatic.
- **Security** — Authelia SSO + TOTP + OIDC, CrowdSec (cluster engine + an agent sidecar),
  key-only SSH, UFW (default-deny inbound), source-route rejection. See
  [`docs/hosts/security-tools.md`](docs/hosts/security-tools.md).

## Quality gates (pre-commit)

The repo uses [`prek`](https://prek.j178.dev) (`prek.toml`): YAML/JSON lint,
`gitleaks`, rendered-template validation (config + Home Assistant + Grafana),
secret-rotation-registry sync, `ruff` (lint + format), and a fixed set of static `pytest` files,
not the whole suite.

```bash
prek run --all-files
```

## Adding a service

Almost every new service is a **k8s** workload: add a role under `k8s/roles/<name>/`
rendering its manifests (Deployment/Service/IngressRoute/PVC), then an entry in
`k8s/services.yml` `containers_list`. Position in the list
doesn't matter — the renderer toposorts on derived Traefik-CRD and authelia edges, plus any
`depends_on:` the entry declares — so add it wherever reads best. Deploy tags derive from
the name.

A service that must run on the Pi is a component under `hosts/components/`, listed in
`hosts/daniel-pi0/package.yml`. See `CLAUDE.md` → "Project Overview".
