# traefik — the cluster ingress edge

Traefik terminates TLS. Every routed k8s role depends on it
(`tests/deploy/test_k8s_toposort.py::test_the_derived_traefik_edge_agrees_with_the_render`),
and through it on the `traefik-crds` tag (`k8s/roles/traefik-crds/`) that holds the
IngressRoute/Middleware CRDs those roles' manifests use.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=traefik` gates the rollout
- **Images:** `ghcr.io/danielh2018/crowdsec` (built by crowdsec), `traefik`
  (`traefik_k8s_image`), `alpine` (`k8s_alpine_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claim:** `traefik-acme` (daily -> R2)
<!-- /generated_from -->

- **Traefik's API and dashboard are off.** The static config has no `api:` block, and its
  `DECIDED:` marker says why. Grafana's Traefik board shows what the edge is doing.
- **`traefik-acme` is the `acme.json` cert store** (`Recreate`, ReadWriteOnce — two Traefiks
  writing it corrupt it).

The working-out behind the rules below is `docs/edge/traefik-plugins-and-startup.md` (how
the plugins ship, how a failed load looks, the forwarded-header chain, origin-pull, the 421 incidents).
How the CrowdSec sidecar starts is in `docs/edge/crowdsec-waf-record.md`.

## Flux applies it

- **Its prerequisites and checks.** The `traefik-crds` tag installs the CRDs, and traefik's
  Kustomization depends on it. `rbac.yaml`, which `builder_lib/rbac.py` writes, carries the RBAC.
  Observability's `TraefikIngressAddressNotPinned` rule checks the reserved VIP. It carries
  `verify="true"`, so the soak fails a revision that changes traefik while it fires.
- **The RBAC carries `kustomize.toolkit.fluxcd.io/prune: disabled`** on each watched
  namespace's Role and RoleBinding. There is no ClusterRole. This tag
  prunes, and a pruned grant drops traefik's Secret informers: the edge fails green.
- **The CRDs are the `traefik-crds` role's**, an in-tree copy of upstream's definitions whose
  tag renders `prune: false`. `k8s/roles/traefik-crds/CLAUDE.md` has why the
  copy cannot sit in this tag: `attach_vendored` refuses a tag that vendors files while its
  render holds a placeholder, and this one holds six. A minor bump of this role's image needs
  a refresh of that copy, which `tests/k8s/edge/test_traefik_crds.py` enforces.

## Plugins and the startupProbe

- **A startupProbe, not `/ping`, is what proves this pod has routers.** `/ping` answers 200
  from the moment the process starts, and a plugin that does not load leaves every router on
  the https entrypoint rejected behind a 3/3 Ready pod — a 3.5-hour fleet outage.
  The probe targets `builder_lib/routes.py:edge_selfcheck_route`, a router of
  Traefik's own backed by `ping@internal`, so the failure that kills every app route kills it
  too. Three constraints hold it together — the entrypoint, the path and matching on a path
  rather than a Host — and `tests/services/traefik/test_traefik_edge_selfcheck.py` ENFORCES
  all three. The route also names no TLS options (`core.strictTLSOptions` disables a router
  with no Host that names one), which `tests/k8s/edge/test_k8s_manifests_routes.py` holds.
- **A rejected bouncer key is refused before the roll by `traefik-precheck`**
  (switched on through `traefik_k8s_bouncer_key_precheck`). The startupProbe also
  catches a key the LAPI rejects, through AppSec's 401, but only on the new pod, and the roll
  is `Recreate`. The Job, `k8s/roles/traefik/builder.py:precheck`, runs after `crowdsec`
  and before `traefik`, sends the key to the LAPI as a HEAD, and fails on a 403, so Flux
  holds `traefik` while the old pod serves. The Job and its netpol-baseline fence peer
  deadlock in one revision, so a change that removes the peer switches the Job off first;
  the default's `DECIDED:` comment has the chain.
  `tests/test_traefik_bouncer_key_precheck.py` pins the request and the render.
- **Traefik downloads no plugin.** An entry under `experimental.plugins` is fetched at every
  process start, and one failed fetch takes down every route, so every plugin is a
  `localPlugins` entry that a ConfigMap mounts under `/plugins-local`. Never add a download at
  start, in an init container either.
- **The bouncer is a pinned copy of upstream's source**, `files/plugins/crowdsec-bouncer/`. To
  bump it, move `traefik_k8s_bouncer_plugin_version` and run
  `uv run python scripts/dev/vendor_manifest.py traefik`. CI fails a bump without the refresh,
  and an edit to the copy (`tests/k8s/flux/test_vendored_manifests_match_their_pins.py`).
- **Do not break the live pod to see a failed load — it is measured**, in that page's section on
  a wrong mount.
- **The bouncer runs with `metricsUpdateIntervalSeconds: 0`**, because nothing reads its usage
  metrics. The `DECIDED: no usage-metrics ticker` comment in `defaults/main.yml` has the
  ruling, and the `the-bouncer-runs-no-usage-metrics-ticker` row of
  `tests/k8s/rendered_properties/_edge_property_rows.py` pins the value.
- **A change to the bouncer's settings rolls Traefik**, through the `checksum/bouncer` pod
  annotation (`builder_lib/middlewares.py:bouncer_checksum`). The settings are
  `traefik_k8s_bouncer_settings`, which `crowdsec-verify` also digests. The plugin starts its poll once per
  process, so a Middleware edit alone leaves the old settings in force.
- **`cloudflare-realip` is written in this repo** (`files/cloudflare-realip/`), and gated with
  the bouncer so the startupProbe covers it.
- **`sessionstrip` is written in this repo** (`files/sessionstrip/`). It removes the sign-in
  cookies from a request, and the `session-strip` Middleware names it. Every app route reaches
  it, and a route that names a plugin Traefik did not load answers 404. A route written whole, not through
  `scripts/renderer/builders/edge.py`, names `authelia` or `session-strip` itself.
- **A name mismatch disables EVERY plugin at startup**, across `experimental.localPlugins`, the
  Middleware, the volume's items and the manifest's `import`. So does an imported package that
  is not mounted. `--dry-run` sees neither; `tests/k8s/edge/test_traefik_local_plugins.py`
  checks both.

## Client identity and TLS

- **The https entrypoint rewrites a Cloudflare request's X-Forwarded-For to
  CF-Connecting-IP, first in its chain.** Cloudflare appends the client address to any XFF the
  client sent, so without it the leftmost entry is client-chosen — and Authelia logs that
  entry as `remote_ip` while the CrowdSec agent bans on it.
- **The access log's `ClientHost` is the whole X-Forwarded-For chain, and every reader takes
  its rightmost entry** — the access-log handler wraps outside the entrypoint
  middlewares, so it records the field before `cloudflare-realip` runs. A harness that sends
  the header from a trusted source proves nothing about either reader.
- **Only Cloudflare is a trusted forwarder** (`forwardedHeaders.trustedIPs`); `lan_subnet`
  is not trusted, and `templates/config/traefik.yml.j2`'s `DECIDED:` comment has why.
- **Every public `x.<domain>` router requires Cloudflare's origin-pull client certificate**
  — the `cloudflare-origin-pull` TLSOption, rendered by
  `scripts/renderer/builders/route_copies.py`. Traefik picks TLS options by SNI, so
  `scripts/renderer/builders/edge.py:ingressroutes` writes public and `.local.` hosts as two
  objects and only the public one names the option.
  `tests/k8s/edge/test_public_routes_require_cloudflare_origin_pull.py` holds two traps:
  every router on one host names the SAME option in the same namespace, or Traefik disables
  them all, and the option resolves in the ROUTE's namespace.
- **SNICheck pins the TLS-options name per CONNECTION, so a 421 outlives the misconfiguration
  that caused it.** **The only recovery is to make the client redial**, which
  is why a restart fixes it and a config change does not. It wedged the Pi's Alloy and the
  kube-apiserver's OIDC fetches for hours while fresh curls answered 200.
  observability's `TraefikRouter421` pages on a per-router rate that stays up for 10 minutes.
- **`allowEmptyServices` keeps a router whose backend has no ready endpoints**,
  which is what opened that router-less window on a reboot. `templates/config/traefik.yml.j2`
  carries the `DECIDED: keep a router` marker, and
  `tests/services/traefik/test_traefik_watched_namespaces.py::test_empty_services_keep_their_router_is_clean`
  pins the flag.

## Pod plumbing

- An initContainer runs `chmod 600 /data/acme.json` on every start: kubelet's `fsGroup`
  handling ORs group bits into every file on the volume at mount time, which flips
  Traefik's own `0600` back to `0660` and makes it refuse to load the ACME account.
- **A second initContainer, `crowdsec-config-install`, seeds the CrowdSec sidecar's
  `/etc/crowdsec`** with its acquisition and its whitelist, and creates the access log. It and
  the sidecar come from `scripts/renderer/builders/crowdsec.py`. The
  traefik `containers_list` entry declares `depends_on: [crowdsec]` because that sidecar logs
  into the crowdsec engine's LAPI, whose machine credential the crowdsec role registers.
- **Only the `traefik` container holds a Kubernetes token.** The pod does not automount one. The
  `traefik-api-token` volume projects the token, the CA and the namespace at the standard path,
  which is the only path Traefik's in-cluster client reads. The
  `a-shared-pod-automounts-no-named-token` row of
  `tests/k8s/rendered_properties/_workload_property_rows.py` fails when the pod automounts it.
- **The `access-log-rotate` sidecar replaces credentials in the lines it prints**, by the same
  rules as the log collector (`k8s/roles/loki-homelab/docs/loki-homelab-pipelines.md`). `tail` feeds
  an `awk` filter through the named pipe `access.log.pipe` in the log volume, and the loop restarts
  both when either ends. The log file keeps the full line, because the CrowdSec agent reads it there.
  `tests/services/traefik/test_traefik_access_log_rotate_stops.py` runs the script with BusyBox's
  tools.
- Ports are unprivileged inside the pod (`8000`/`8443`/`8082`); the Service maps the
  public `80`/`443` to them, avoiding `NET_BIND_SERVICE`. `runAsUser` is pinned to
  `traefik_k8s_uid` (65532).
