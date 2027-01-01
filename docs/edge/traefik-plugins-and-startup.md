# Traefik Plugins and Startup

Traefik receives every web request to the homelab and passes it to the right service. Three plugins
run inside it: one finds the visitor's real address, one asks CrowdSec whether that address is
banned, and one removes the sign-in cookies before a request reaches an app. This page says how Traefik starts,
how to change a plugin, how it knows who a visitor is, and what to do when a client keeps getting a
421 error.

`k8s/roles/traefik/CLAUDE.md` holds the rules for editing the role.

## How Traefik starts

Traefik needs no internet to start. Every plugin ships with the pod, and so do CrowdSec's rules
([How CrowdSec starts without the internet](crowdsec-waf-record.md#how-crowdsec-starts-without-the-internet)).

| Plugin | What it does | Source | ConfigMap |
|---|---|---|---|
| `cloudflarerealip` | Finds the visitor's address behind Cloudflare | `files/cloudflare-realip/`, written in this repo | `traefik-cloudflare-realip` |
| `bouncer` | Refuses an address CrowdSec has banned | `files/plugins/crowdsec-bouncer/`, a pinned copy of upstream's release | `traefik-crowdsec-bouncer` |
| `sessionstrip` | Removes the sign-in cookies before a request reaches an app | `files/sessionstrip/`, written in this repo | `traefik-sessionstrip` |

One volume mounts all three under `/plugins-local/src/<module>/`, and the static config lists them
under `experimental.localPlugins`. Never list a plugin under `experimental.plugins`: Traefik then
downloads it at every start, does not retry, and serves nothing if the download fails.

**The pod is Ready only once Traefik can route.** The startup probe asks for a route of Traefik's
own, `k8s/roles/traefik/builder_lib/routes.py:edge_selfcheck_route`. That route passes through the
same CrowdSec step as every service, so a fault that breaks every service breaks the probe too.
`/ping` cannot show this, because it answers 200 as soon as the process runs.

`tests/services/traefik/test_traefik_edge_selfcheck.py` holds three rules for that route:

- It stays on an entrypoint whose chain names the `crowdsec` Middleware.
- The probe asks for the route's own path.
- The route matches on a path and not on a host name. The probe sends no host name in its TLS
  handshake, and Traefik answers 421 when the two disagree.

The route also names no TLS options, because Traefik disables a route that names one and has no
host name. `tests/k8s/edge/test_k8s_manifests_routes.py` checks that.

## When Traefik stops

The roll is `Recreate`, so the new pod starts only after the old one exits. A stopping Traefik
waits 2 seconds for open connections and then closes them, so a download or a stream that is still
running is cut.

## When a plugin fails to load

One plugin that fails to load disables all of them, and every route answers 404. `/ping` stays
green, so look at the pod: it never becomes Ready, and its log says `Plugins are disabled because an
error has occurred.` The rest of the line names the cause:

| The log also says | Cause |
|---|---|
| `failed to open the plugin manifest plugins-local/src/…/.traefik.yml` | The plugin's directory is mounted under the wrong name |
| `failed to create Yaegi interpreter: failed to import plugin code` | A package the plugin imports is missing. The line names it |

A restart mounts the same files, so it does not help. Correct the render or revert the change.
`--dry-run` cannot find either mistake. `tests/k8s/edge/test_traefik_local_plugins.py` checks the
names, the bouncer's bytes and the imported packages before a merge.

Do not break the live pod to see this happen. The table comes from a test on 2026-12-23 with the
`traefik:v3.8.1` release and no network.

## Changing a plugin

To move the bouncer to another release, set `traefik_k8s_bouncer_plugin_version` and refresh the
copy. A Renovate bump arrives with the version alone, and CI fails until the refresh is
committed on its branch:

```bash
uv run python scripts/dev/vendor_manifest.py traefik
```

Never edit a file under `files/plugins/`: the pin refuses it, and the next refresh drops it. The pin
is `tree_sha256` in `k8s/roles/traefik/defaults/main.yml`, and `scripts/dev/vendor_manifest.py
--check` holds the files to it in CI. The copy ships as `binaryData`, because Flux substitutes into
this role's text and would change a `${` in upstream's Go.

Before a change to a plugin's source lands, run it under the release binary of
`traefik_k8s_image`'s version, with the source in a local `plugins-local/src/<module>/` tree. A
mistake in the source appears only when Traefik starts.

**The bouncer reports no usage metrics, on purpose.** Nothing in the cluster reads them, so the
Middleware sets `metricsUpdateIntervalSeconds: 0`. The `DECIDED: no usage-metrics ticker` comment
in `k8s/roles/traefik/defaults/main.yml` holds the ruling. To turn them on, open an issue
first. The change needs a restart of the Traefik pod, not only a Middleware edit, and a watch of
the CrowdSec API's `GET /v1/decisions/stream` log for gaps of 600s or 1200s. An old release had a
fault there that delayed bans.

## Only the sign-in page receives the sign-in cookies

Traefik passes the sign-in cookies to Authelia and removes them before it passes the request to the
app. An app's own cookies pass through.

- A route behind the login names the `authelia` chain, whose last step is `session-strip`.
- A route without the login names `session-strip` itself.
- Only the portal's two routes and Traefik's self-check route name neither.
  `tests/k8s/edge/test_route_gates.py` checks every route.

## How Traefik knows a visitor's address

A request through Cloudflare reaches Traefik from one of Cloudflare's own addresses. Cloudflare
adds the visitor's address at the right-hand end of the `X-Forwarded-For` header. A visitor can
write anything to the left of it, so only the rightmost entry can be trusted.

`cloudflare-realip` writes the visitor's address into `X-Real-Ip` too. Traefik drops an `X-Real-Ip`
that any other source sends and writes the address of the connection there. Each rate limit counts by
that header, so one limit serves a public and a home name
(`k8s/roles/traefik/builder_lib/middlewares.py:CLIENT`).

The access log's `ClientHost` field holds that whole chain, because Traefik writes the field before
`cloudflare-realip` runs. From a source that is not Cloudflare, Traefik drops the header and logs
the address of the connection. The CrowdSec agent beside Traefik takes the rightmost entry,
through the `crowdsecurity/traefik-logs` parser from hub version 1.5. The agent takes the hub's
newest version at each start with internet.

**A test that sends `X-Forwarded-For` straight from a trusted source proves nothing about that
reader.** It skips the entry Cloudflare adds, so its leftmost entry is also its rightmost.

## Only Cloudflare can open a public name

A public host name accepts a connection only from a client that shows Cloudflare's certificate.
Anyone else fails the TLS handshake, even from an address inside Cloudflare's ranges. A `.local.`
name asks for no certificate, because a LAN or WireGuard client has none.

- Cloudflare shows the certificate because the zone has Authenticated Origin Pulls on. That is a
  setting in Cloudflare's console, which
  [External Dependencies](external-dependencies.md#cloudflare) lists.
- The traefik role renders the `cloudflare-origin-pull` TLSOption
  (`k8s/roles/traefik/builder_lib/middlewares.py:edge_middlewares`) and the Secret it checks
  against (`k8s/roles/traefik/builder_lib/configs.py:origin_pull_ca`). The Secret holds Cloudflare's published certificate authority, which
  expires on 2029-11-01.
- `scripts/renderer/builders/edge.py:default_ingressroutes` renders each service's public and
  `.local.` names as two objects, `<name>-public` and `<name>`. Only the public one names the option.

`tests/k8s/edge/test_public_routes_require_cloudflare_origin_pull.py` guards two mistakes:

- Every router on one host must name the same option, in the same namespace. If they differ,
  `core.strictTLSOptions` makes Traefik disable them all, and the host stops answering.
- Traefik looks up the option and its Secret in the route's own namespace, so every route is in
  `homelab`. A route to a Service elsewhere, such as `grafana`, dials an alias
  (`scripts/renderer/builders/edge.py:alias_service`).

A request whose host name does not match the name in its handshake gets a 421, so nobody can avoid
the certificate by handshaking as a LAN name.

To verify from the LAN: `curl -k --resolve <svc>.<domain>:443:<VIP>
https://<svc>.<domain>/` fails the handshake, `https://<svc>.local.<domain>/` answers without
a certificate, and the public name through Cloudflare answers.

## When a client keeps getting a 421

**Restart the client.** A change to Traefik does not help, and a fresh `curl` to the same address
answers 200 the whole time.

Traefik records which TLS options a connection uses once, at the handshake. A client that connects
while its host has no route gets the default options, and Traefik then answers 421 to every request
on that connection. Only a new connection clears it.

A route that changes to other TLS options has the same effect. Cloudflare keeps its connections to
Traefik open, so a public name can answer 421 on and off until each old connection has been idle for
3 minutes or Traefik restarts. Send no repeated checks to that name meanwhile, because each one keeps
its connection open. Reverting the change starts the same fault again.

The request never reaches a service, so the per-service error alerts stay quiet.
`TraefikRouter421` posts a warning when one route keeps answering 421 for 10 minutes.

`allowEmptyServices` in `k8s/roles/traefik/templates/config/traefik.yml.j2` prevents the usual cause.
It keeps the route of a service whose pods are all down, so a client gets a 503 it can retry. A
421 is still possible when Traefik rejects a route for another reason, such as a missing Middleware.

## Why it works this way

- **2026-09-06.** The bouncer's download timed out at start. Every route was rejected while the pod
  read Ready, and every service answered 404 for 3.5 hours. The startup probe exists because of it.
  The plugins ship with the pod for the same reason.
- **2026-09-27.** After a restart, the Pi's log shipper and the Kubernetes API's login checks were
  stuck on 421 for 4 to 5.5 hours. The alert and `allowEmptyServices` followed. Over the 24 days to
  2026-12-26, with a restart each week, Traefik answered about eleven 421s in all.
