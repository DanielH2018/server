# Traefik record

`k8s/roles/traefik/CLAUDE.md` is the role doc, and it keeps the rules. This page is the working-out behind them, in two halves. The first half covers startup: the outage that bought the startupProbe, how a plugin that does not load fails, how both plugins ship with the pod, and how to change one. The second half covers client identity and TLS: the incidents that fixed each `X-Forwarded-For`, origin-pull and 421 rule, the verification commands, and the source trail for `allowEmptyServices`. A session reads it when it edits the plugin, probe, routing or TLS wiring (#2989).

## The outage the startupProbe exists for

`/ping` answers 200 from the moment the process starts. On 2026-09-06 the boot-time download
of the CrowdSec bouncer plugin timed out, the `crowdsec` Middleware the `https` entrypoint names
resolved to `invalid middleware type`, every router on that entrypoint was rejected, and the
pod sat 3/3 Ready serving 404 to the whole fleet for 3.5 hours (#1322).

The probe targets `k8s/roles/traefik/builder_lib/routes.py:edge_selfcheck_route`, a router of Traefik's own on the
`https` entrypoint backed by `ping@internal`, so the same failure that kills every app route
kills it too and kubelet restarts the container instead.

Three constraints hold it together, all ENFORCED by
`tests/services/traefik/test_traefik_edge_selfcheck.py`: the route stays on an entrypoint
whose chain names the `crowdsec` Middleware, the probe path stays the route's own, and the
route matches on a path rather than a Host. A kubelet probe sends no SNI, and Traefik
answers a matched `Host()` router with 421 when SNI and Host disagree.

## Both plugins ship with the pod, so Traefik downloads nothing at start

Traefik downloads each plugin under `experimental.plugins` at every process start, and it does
not retry. A failed download disables every plugin, so an edge that restarted during an internet
outage served nothing on the LAN either (#13244). The static config therefore lists both plugins
under `experimental.localPlugins`:

| Plugin | Source | ConfigMap |
|---|---|---|
| `cloudflarerealip` | `files/cloudflare-realip/`, written in this repo | `traefik-cloudflare-realip` |
| `bouncer` | `files/plugins/crowdsec-bouncer/`, a pinned copy of upstream's release | `traefik-crowdsec-bouncer` |

One projected volume puts both under `/plugins-local/src/<module>/`, where Traefik looks for
them. The bouncer's copy holds upstream's `.traefik.yml`, its Go source without the tests, the
packages it vendors, and the licences. It ships as `binaryData`, because Flux substitutes into
this tag's text and would change a `${` in upstream's Go.

Traefik verified the download against the plugin registry's hash. `tree_sha256` in
`k8s/roles/traefik/defaults/main.yml` pins the copy instead, and
`scripts/dev/vendor_manifest.py --check` holds the files to it in CI.

The pod's `crowdsec-agent` sidecar still reads CrowdSec's hub over the internet at every start
(#13245). While that fails, the sidecar tries again inside its running container, so Traefik stays in
its Service and only detection is lost (`docs/edge/crowdsec-waf-record.md`, *A sidecar that
crash-loops takes its host app out of the Service*).

## A wrong mount disables every plugin, and `/ping` stays green

Measured 2026-12-23 with the release binary of `traefik:v3.8.1` and no network. The rendered
config, Middlewares and ConfigMaps ran against stub CrowdSec and Kubernetes APIs:

- **With the bouncer's directory under another name**, Traefik logged `Plugins are disabled
  because an error has occurred.` with `failed to open the plugin manifest
  plugins-local/src/github.com/maxlerebourg/crowdsec-bouncer-traefik-plugin/.traefik.yml`.
- **With one imported package left out**, it logged the same message with `failed to create Yaegi
  interpreter: failed to import plugin code`, and named the import.
- In both cases `/ping` answered 200, and the self-check route and every other route on the
  `https` entrypoint answered 404. `cloudflare-realip` was disabled too, though its own files
  were in place.

In the cluster the startupProbe turns this into a pod that never becomes Ready. A restart mounts
the same files, so only a corrected render or a revert recovers it.

`--dry-run` cannot see either mistake. `tests/k8s/edge/test_traefik_local_plugins.py` checks the
rendered mount: the names agree, the bouncer's bytes are the pinned ones, and every package a
plugin imports is there.

**HISTORY —** on 2026-09-10 a deploy named a bouncer version that did not exist, for four minutes
on `traefik:v3.7.12`. The routes failed the same way. The container restarted about every 30s and
the pod never became Ready, which is the evidence that the probe stops a green-but-dead edge. Do
not repeat that on the live pod.

The self-check route has no `Host()`, so Traefik logs `No domain found in rule PathPrefix(...)`
at boot and uses the default TLSOption for it. That line is expected.

## Why the bouncer reports no usage metrics

Nothing in the cluster reads the bouncer's usage metrics. They only fill the bouncer's
dropped-request counts in `cscli metrics`, so the Middleware sets
`metricsUpdateIntervalSeconds: 0` and the plugin starts no metrics ticker. The
`DECIDED: no usage-metrics ticker` comment in `k8s/roles/traefik/builder_lib/middlewares.py` holds the ruling.

Plugin v1.7.1 had a defect with the default 600s ticker: it intermittently stopped the 60s
stream ticker for 600s or 1200s, and a ban or an unban made in that window did not reach the
edge (#2752). Upstream fixed it in v1.8.0 (`maxlerebourg/crowdsec-bouncer-traefik-plugin#399`,
for #377), and the cluster runs a later release. To restore the counts, open a new issue: the change
restarts Traefik and needs a watch of the LAPI's `GET /v1/decisions/stream` log for gaps of
600s or 1200s.

The ticker is a package global inside the plugin, so a Middleware edit alone does not stop a
running one. The Traefik pod has to restart, and the manifests rollout-restart does that.

## Changing a plugin

To move the bouncer to another release, set `traefik_k8s_bouncer_plugin_version` and refresh the
copy. A Renovate bump arrives with the version alone, and CI fails until the refresh is
committed on its branch:

```bash
uv run python scripts/dev/vendor_manifest.py traefik
```

Never edit a file under `files/plugins/`: the pin refuses it, and the next refresh drops it.

A Yaegi error appears only when Traefik starts, as `Plugins are disabled because an error has
occurred`. Before a change to either plugin's source lands, run it under the release binary of
`traefik_k8s_image`'s version, with the source in a local `plugins-local/src/<module>/` tree.

## The CrowdSec init containers

The traefik pod runs three CrowdSec init containers ahead of its agent sidecar, and their order is load-bearing. `docs/edge/crowdsec-waf-record.md` (*Sidecar agent seeding*) holds what each one works around, for this pod and for authelia's.

## The access log's `ClientHost` is a chain, and readers take its rightmost entry

The access-log handler wraps outside the entrypoint middlewares, so it records `ClientHost`
before `cloudflare-realip` runs (#2446). From a Cloudflare source the field reads
`<client-sent>, <client>`: Cloudflare merges any client-sent header lines and appends the
address it saw, so only the rightmost entry is not client-chosen. From any other source
`forwardedHeaders` has already dropped the header, which leaves the connection address.

Two readers take that rightmost entry. The CrowdSec agent sidecar's
`crowdsecurity/traefik-logs` parser does from hub version 1.5 (hub PR #1665), and the
sidecar's `hub upgrade` floats that version at every start rather than pinning it.
`k8s/roles/crowdsec/files/remote_allowlist.py:authenticated_clients` takes the same
entry, so the allowlist holds the address CrowdSec bans.

On 2026-09-22 a scanner sent `X-Forwarded-For: 127.0.0.1` through Cloudflare, and Traefik
logged `127.0.0.1,195.178.110.72`. The agent's single-event alert on that line named
195.178.110.72.

**A harness that sends `X-Forwarded-For` straight from a trusted source proves nothing about
either reader**: it skips Cloudflare's append, so its leftmost entry is also its rightmost.

## Cloudflare origin-pull, and the two traps the guard exists for

`scripts/renderer/builders/route_copies.py` renders the `cloudflare-origin-pull` TLSOption
(`modern` plus `clientAuth: RequireAndVerifyClientCert`) and the `cloudflare-origin-pull-ca`
Secret it verifies against, from `files/cloudflare-origin-pull-ca.crt` — Cloudflare's
published CA, public, provenance and expiry (2029-11-01) in the file header (#1990).

The zone has Authenticated Origin Pulls on, a console setting
[External dependencies](external-dependencies.md#cloudflare) lists, so Cloudflare presents the certificate on every
origin connection; a direct client with a public SNI fails the handshake even from inside
`cloudflare_ips`' IPv4 ranges, which are all the #1974 netpol on :8443 checks. Traefik picks TLS options by
SNI, so `scripts/renderer/builders/edge.py:default_ingressroutes` renders the public and `.local.` hosts as two objects
(`<name>-public` and `<name>`) and only the public one names the option; a LAN or WireGuard
client holds no certificate.

`tests/k8s/edge/test_public_routes_require_cloudflare_origin_pull.py` exists for two traps:

- Every router on ONE public host must name the SAME option, or Traefik falls back to the
  default options, which require nothing — the bypass documents and healthchecks' ping twin
  share hosts with the main objects.
- The option and its Secret resolve in the ROUTE's namespace, so observability carries the
  observability copies for `grafana`.

A request whose Host header maps to a different option than its SNI (no SNI, or a `.local.`
SNI with a public Host) is answered 421 before any router sees it, so the certificate cannot
be dodged by handshaking as a LAN name.

To verify from the LAN: `curl -k --resolve <svc>.<domain>:443:<VIP>
https://<svc>.<domain>/` fails the handshake, `https://<svc>.local.<domain>/` answers without
a certificate, and the public name through Cloudflare answers.

## Why a 421 outlives the misconfiguration that caused it

Traefik's SNICheck records the TLS-options name once per CONNECTION, at handshake time, and
answers 421 to every later request on that connection whose router declares a different name
(#2747, #2749). A handshake whose SNI maps to no router records `default`, so a long-lived
client that connects while its host has no router gets 421 forever once the router returns
naming `modern`.

On 2026-09-27 that wedged the Pi's Alloy (`loki.write` dropping every batch) and both of the
kube-apiserver's OIDC discovery fetches, for 4h15m and 5h30m respectively, while a fresh
`curl` to the same URLs answered 200 throughout. The only recovery is to make the client
redial, which is why a restart fixes it and a config change does not.

The request never reaches a backend, so the per-service 5xx and latency rules are blind and
`TraefikEntrypoint404Flood` counts a different code. Observability's `TraefikRouter421` reads
the per-router 421 rate instead and pages when one stays up for 10 minutes (#2757).

## The router-less window `allowEmptyServices` closes

The CRD provider drops a route whose Service has no endpoints (`no servers found for
homelab/loki-homelab`, 07:49:00Z–07:49:35Z on the reboot, 16s before the first 421 — #2747,
#2758). `k8s/roles/traefik/builder_lib/configs.py:static_config` keeps the router instead, so the handshake records the
router's own option and the client retries through a 503; its `DECIDED: keep a router` marker
has the source trail.

Traefik itself serves nothing before its first CRD sync, because the startupProbe that gates
readiness targets an IngressRoute. A 421 can still arise when a router is rejected for another
reason, such as a missing Middleware, so the redial recovery above still applies. This is
reasoned from Traefik's source; the next weekly reboot is its measurement.
