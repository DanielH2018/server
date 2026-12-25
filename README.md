# Server Homelab

A **k3s** homelab managed as infrastructure-as-code: **Flux** applies the cluster from git,
and each host installs a signed **Debian package** built from the repo. A small residual
**Docker** footprint stays on the Pi. Services are fronted by **Traefik** with **Authelia** SSO,
secrets encrypted with **SOPS/age**, storage on **Longhorn**, and reverse-proxied behind
**Cloudflare**.

<!-- The exact count is whatever `containers_list` says in k8s/services.yml — don't
     restate a precise number here or in CLAUDE.md; two hand-maintained copies drift apart
     (they read 44 and 49 while the real total was 52). -->

```bash
grep -c '^  - name:' hosts/*/vars.yml   # the actual per-host tally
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
| `daniel-box` | k3s server (control plane) | Runs almost every workload. Traefik edge, Authelia SSO + OIDC issuer, Pi-hole DNS, Longhorn storage, CrowdSec. Internet-exposed via Cloudflare, and the **public WireGuard endpoint** (wg-easy, 51820/udp — the router forward moved here). `homelab-checkout-sync` keeps its primary checkout at `origin/master`. |
| `daniel-server` | k3s agent node | Intel XE iGPU, LVM storage, UPS hardware + the NUT shutdown chain. **Docker uninstalled 2026-08-14** — it hosts no Compose services. |
| `daniel-pi` | Raspberry Pi — Docker | **LAN-only** except one port: the router forwards 51822/udp to its backup WireGuard, a host service. Never on the tunnel. A small utility stack (autoheal and its docker-proxy-lifecycle) makes it the only remaining Docker host. |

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
  components/         # Units, timers and scripts a host package installs; the Pi's
                      #   Docker services are pi-compose/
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

**The Pi's rendered Compose project is not in this repo.** The `homelab-daniel-pi` package
installs it at `/usr/lib/homelab/compose/` on `daniel-pi`, the only Docker host; neither
cluster node runs Docker. Edits there are overwritten by the next package version: always
change `hosts/components/pi-compose/services/<svc>/` instead. The cluster's equivalent is the
manifests rendered from `k8s/roles/`.

## Ingress and segmentation

Traefik is the single ingress on `daniel-box`, routing to workloads via Traefik
`IngressRoute` CRDs; Authelia gates protected routes via forward-auth middleware and issues
OIDC tokens for apps that speak it. Cloudflare proxies the public hostnames; `*.local.<domain>`
names are resolved by Pi-hole on the LAN and are not exposed.

```mermaid
flowchart TD
    net[Internet] --> cf[Cloudflare DNS + proxy]
    cf --> traefik[Traefik ingress — daniel-box]
    traefik -. forward-auth .-> authelia[Authelia SSO + 2FA + OIDC]

    subgraph cluster["k3s cluster (daniel-box server, daniel-server agent)"]
      traefik
      authelia
      crowdsec[CrowdSec engine]
      apps["apps · pihole · n8n · code-server · karakeep · freshrss · livesync · wg-easy"]
      media["media · jellyfin · arr-stack · qbittorrent · bazarr"]
      monitoring["monitoring · prometheus · grafana · scrutiny · loki"]
      longhorn[(Longhorn PVs)]
    end

    traefik --> apps
    traefik --> media
    traefik --> monitoring
    apps --- longhorn
    media --- longhorn
    monitoring --- longhorn

    subgraph pi["daniel-pi — Docker, LAN-only"]
      wg[backup WireGuard] --- autoheal[autoheal · log forwarder]
    end
```

Network segmentation is **not** blanket-enforced: only a few roles define NetworkPolicies
(`n8n`, `prowlarr`, `registry`) — everything else is reachable pod-to-pod within the
namespace. Where policies do exist, kube-router enforces **ingress** and **egress** rules. An egress
rule does not cover the first seconds of a pod's life (ADR-0009).

## How deploys work

A k3s workload deploys through `promote` and Flux once its PR merges. No script deploys a
workload by hand.

- **The render** — `homelab_render.py` orders `k8s/roles/<name>` with `build_k8s_dep_map` /
  `toposort_containers` (`scripts/renderer/template_filters/toposort.py`, unit-tested in
  `tests/deploy/test_toposort.py`). A role rendering a Traefik CRD gets an edge onto
  `traefik`, which installs the CRDs every later `IngressRoute` depends on; a gated entry (`scripts/lib/container_entry.py:gated`) gets one onto
  `authelia`, which creates the middleware other routes reference. Both are derived from the
  role's own templates/entry, not hand-listed; an edge no template carries (crowdsec before
  traefik, for the LAPI machine credential) is declared as `depends_on:` on the entry instead.
  List order in `k8s/services.yml` is only the sort's tiebreak.

- **The Pi's containers** are `compose_services` entries that its `homelab-daniel-pi` package
  deploys. No host_vars file carries a `containers_list`. The Pi's ordering,
  docker-proxy-lifecycle before autoheal, is the service file's `depends_on`, and
  `hosts/lib/tests/pi_compose/test_pi_compose_autoheal.py` pins it.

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
  tree is the single source of truth and is mounted into the cluster Grafana, which is why
  the role survives the migration despite not being in any `containers_list`.
  `monitor-bridge` exports Prometheus/Longhorn signals (backup freshness, disk, memory) as
  gauges that page through Alertmanager.
- **Backups** — Longhorn takes scheduled volume backups to **Backblaze B2**; the per-volume
  tier (daily / weekly / no-backup) and its rationale are in
  [`docs/adr/background/longhorn-backup-tiering.md`](docs/adr/background/longhorn-backup-tiering.md). Recovery procedure:
  [`docs/recovery/longhorn-disaster-recovery.md`](docs/recovery/longhorn-disaster-recovery.md). The Pi's own
  data is covered by `pi-peer-backup`. **Kopia is retired** (2026-08-13; repo deleted
  2026-08-14) — [`docs/archive/kopia-disaster-recovery.md`](docs/archive/kopia-disaster-recovery.md) is kept
  only as history.
- **Updates** — **Renovate** opens PRs for version-pinned images and the pinned `prek.toml`
  hook revisions (see [`renovate.json`](renovate.json)); it requires installing the Renovate
  GitHub App on the repo once. Watchtower was retired with the migration — image updates are
  PR-driven, not automatic.
- **Security** — Authelia SSO + TOTP + OIDC, CrowdSec (cluster engine + agent sidecars),
  key-only SSH, UFW (default-deny inbound), source-route rejection. See
  [`docs/hosts/security-tools.md`](docs/hosts/security-tools.md).

## Quality gates (pre-commit)

The repo uses [`prek`](https://prek.j178.dev) (`prek.toml`): YAML/JSON lint,
`gitleaks`, rendered-template validation (compose + config + Home Assistant + Grafana),
secret-rotation-registry sync, `ruff` (lint + format), and the `pytest` suite.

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

For the Pi's Docker services, the `new-container` skill adds a `pi-compose` service: a
`compose_services` entry in `hosts/daniel-pi/vars.yml` and the service's compose file. See
`CLAUDE.md` → "Project Overview".
