# vaultwarden — Bitwarden-compatible password store

See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=vaultwarden` gates the rollout
- **Image:** `vaultwarden/server` (`vaultwarden_k8s_image`)
- **Route:** `vaultwarden.local.<domain>` (LAN only), no Authelia
- **Claim:** `vaultwarden-data` (daily -> R2)
<!-- /generated_from -->

## Notable

- **The source allowlist is the vault API's gate, not the hostname.** The Bitwarden apps and
  extension call the API directly and cannot follow Authelia's 302, so the route carries no
  Authelia. `public_route: false` keeps the name off public DNS, but a hostname is not access
  control, and with no Authelia nothing else stands in front of the login API.
  The `vaultwarden-lan-only` ipAllowList (`k8s/roles/vaultwarden/builder.py:allowlist`) admits
  `k8s/roles/vaultwarden/defaults/main.yml:vaultwarden_k8s_allowed_sources`, matched on the
  remote address. ENFORCED:
  `tests/services/apps/test_vaultwarden_gate.py::test_every_vault_router_but_the_probes_carries_the_allowlist`.
  The allowlist gates the Traefik path only. The `netpol-baseline` policy admits each node's
  cni0 gateway, so a host process on the pod's node reaches the pod directly.
- **WireGuard peers come in through the primary node's pod subnet.** wg-easy masquerades
  peers, so they reach Traefik as the wg-easy pod's IP, which changes on every restart. The
  allowlist therefore admits
  `k8s/roles/vaultwarden/defaults/main.yml:vaultwarden_k8s_primary_node_pod_cidr`, the /24
  where wg-easy and Traefik are pinned. Every other pod on that node is admitted too. Never
  widen it to another node's subnet or the whole pod CIDR. If wg-easy moves node, move this
  value with it. ENFORCED:
  `tests/services/apps/test_vaultwarden_gate.py::test_the_rendered_allowlist_admits_only_the_primary_nodes_pods_is_clean`.
- **The ingress probe has its own route.** The blackbox prober is a pod, outside the
  allowlist, and it probes the bare host. The `vaultwarden-probe` router admits the pod CIDR to
  exactly `Path(/)`, the static web-vault page. `edge.monitoring_route` cannot do this, because it
  matches a `PathPrefix`, and `/` as a prefix is the whole API.
- **Vaultwarden trusts `X-Real-IP` only from Traefik's node.**
  `k8s/roles/vaultwarden/defaults/main.yml:vaultwarden_k8s_trusted_proxies` is daniel-box's
  pod subnet, where Traefik is pinned. The header keys the login rate limit, so a wider value
  lets a caller pick its own bucket. If Traefik moves node, every client shares one bucket
  until this follows it.
- **No CrowdSec scenario watches Vaultwarden logins, by decision.** A failed login appears
  only in Vaultwarden's own log. Traefik's access log, which the Traefik CrowdSec sidecar
  reads, records it as an ordinary response on `/identity/connect/token`. On this route a
  scenario could ban nothing useful. `local/home-whitelist`
  (`k8s/roles/crowdsec/files/crowdsec-whitelist.yaml`) exempts the LAN. A ban on wg-easy's pod
  IP cuts off every WireGuard peer, because wg-easy masquerades them all to that one address.
  Vaultwarden's own login rate limit already throttles, keyed by the `X-Real-IP` it trusts
  from Traefik's node. The operator set it aside, and the `DECIDED:` marker at
  `k8s/roles/vaultwarden/defaults/main.yml:vaultwarden_k8s_allowed_sources` records it.
  Revisit if the route admits anything beyond the LAN and WireGuard, or if WireGuard peers
  come to arrive with per-peer source IPs. No test fails when the allowlist admits a public
  address, so whoever widens it must check this bullet. Building it takes three steps: set `LOG_FILE` on a shared emptyDir, add a
  CrowdSec sidecar on the `crowdsec_k8s_sidecar_agents` pattern in
  `scripts/renderer/builders/crowdsec.py`, and add a hub collection or a local parser and
  scenario. The repo has no local scenario yet.
- **Signups are off and `/admin` is disabled.** No `ADMIN_TOKEN` is set, so nothing can delete
  a stray account. To register, set `vaultwarden_k8s_signups_allowed: true` and narrow
  `vaultwarden_k8s_allowed_sources` to the registering device's /32 in the same PR. Land it,
  register, then revert both. The device must register from the LAN: a WireGuard peer arrives
  as wg-easy's pod IP, which no /32 can name. While signups are open the list must be one LAN
  /32. Never set `SIGNUPS_DOMAINS_WHITELIST`: a non-empty value opens signups for its domains
  even while `SIGNUPS_ALLOWED` is false.
  ENFORCED:
  `tests/services/apps/test_vaultwarden_gate.py::test_the_rendered_allowlist_admits_only_the_primary_nodes_pods_is_clean`.
  `SIGNUPS_ALLOWED` renders from a bool, because Vaultwarden reads
  an unparsable value as unset, which means open. ENFORCED:
  `tests/services/apps/test_vaultwarden_gate.py::test_signups_render_open_only_from_a_true_bool`.
- **Mail goes through the shared Gmail notify account.** `vaultwarden-secrets` carries `email`
  and `smtp_notify_app_password`, which Authelia, Alertmanager and monitor-bridge also read, so
  rotating that app password touches all four. Mail gives new-device login alerts and email 2FA.
- **Push goes through Bitwarden's US relay.** The installation ID and key come from
  bitwarden.com/host and sit in `vaultwarden_push_installation_id` and
  `vaultwarden_push_installation_key`. Without them the mobile apps sync only when opened.
- **Invitations, org creation, password hints, emergency access and Sends are off.** It is a
  single-user vault with no outside recipients.
- **Website icons are on, kept out of backups and logs.** The icon cache lives in the `/tmp`
  emptyDir, because each cache file is named for a vault domain. `HTTP_REQUEST_BLOCK_REGEX`
  keeps the unauthenticated `/icons/` endpoint from fetching this domain's own routes. The
  icon module logs at warn. Traefik's access log still records each `/icons/<domain>` path.
- **`DOMAIN` must match the route.** WebAuthn credentials and attachment links are built from
  it, so changing the route's exposure means registering every WebAuthn key again.
- **Backup:** `vaultwarden-data` is on the daily R2 tier through `r2_backup_claims` (ADR 0007).
  R2 carries no object lock, so the operator keeps an offline encrypted export as the copy
  that survives a bucket deletion. `docs/recovery/break-glass.md` has the export steps (*The
  offline vault export*) and the kit values that must not live only in this vault. The backup holds `rsa_key*`, which signs API tokens. After a
  suspected backup leak, stop the pod, delete `rsa_key*` and start it again. Every client then
  logs in again. Re-adding the claim to the restore drill's empty-restore waiver is refused.
  ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_empty_waiver.py::test_vaultwarden_is_waived_only_while_it_has_no_replicas`.
- **A move in from another password manager, and the way back, is
  `docs/recovery/vaultwarden-move.md`.** Read it before any import, because a second import
  duplicates every entry.
- **Renovate does not automerge the image** (`k8s_autodeploy: false`). Vaultwarden migrates
  its SQLite schema on start, so an upgrade wants an operator watching.

## Editing

- Manifests: `k8s/roles/vaultwarden/builder.py`. The Service and the host route come from
  `scripts/renderer/builders/edge.py`, off the `containers_list` entry. The builder writes
  the probe route and the allowlist Middleware itself.
- Image pin, Renovate stance, resources, uid, allowlist and trusted proxy:
  `defaults/main.yml`.
