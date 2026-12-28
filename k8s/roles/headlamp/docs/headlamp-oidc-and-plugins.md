# Headlamp Plugins and Login

Headlamp is the web dashboard for the cluster. You sign in through Authelia, and Headlamp forwards
your `id_token` to the Kubernetes API server, which decides what you may do. The dashboard's account
can read and cannot write. This page says how the login and the plugins work.

`k8s/roles/headlamp/CLAUDE.md` holds the rules for editing the role: the two identities and the OIDC
values that must agree.

## A login lasts 18 hours, and the `id_token` is what sets it

Headlamp sends the browser's `id_token` to the API server on every call. It requests no
`offline_access` scope, so Authelia issues it no refresh token, and the login ends when the
`id_token` expires. Authelia's global `id_token` lifespan is 1h. The `headlamp` client therefore
names the custom lifespan `headlamp` in
`k8s/roles/authelia/templates/config/configuration.yml.j2`, which sets the `id_token` and access
token to 18h. Headlamp's own `-session-ttl` (`headlamp_k8s_session_ttl`, 24h) is longer, so it does
not cut the login short. The token grants only the read-only `view` binding, which bounds what a
leaked one is worth.

An expired login sends the browser straight to Authelia and then back to the page you asked for,
because the Deployment passes `-oidc-auto-login`. Headlamp shows its own sign-in page after a logout
or a rejected login. When Authelia or Cloudflare is down, you land on their error page.

To change the length, edit `lifespans.custom.headlamp`. Every other client keeps the global
lifespans. Authelia refuses to start on a client lifespan that `lifespans.custom` does not define, and
`tests/k8s/edge/test_k8s_headlamp_oidc.py::test_every_lifespan_a_client_names_is_defined` holds
that.

## Why the dashboard uses the OIDC Group

Under OIDC, Headlamp does not authorise: the API server does. Your login arrives there as a `User`
in a `Group` that carries none of the ServiceAccount's RBAC. The role therefore binds the Group
everywhere it binds the ServiceAccount.

The API server accepts those tokens from an `AuthenticationConfiguration` file that trusts Authelia.
The `homelab-daniel-box` package ships it (`hosts/components/k3s-server/`).

`headlamp_k8s_oidc_group` is two things joined: the API server's groups prefix and the Authelia
group. The prefix stops an Authelia group name from reading as a built-in `system:` group.

## The issuer is the PUBLIC name, and Headlamp's code is what forces one value

Headlamp reads `-oidc-idp-issuer-url` once at server start and builds one provider for every request
(`oidcAuthConfig.IdpIssuerURL`, `backend/cmd/headlamp.go` at v0.45.0). There is no per-request
issuer. Authelia's `iss` follows the host the request arrived on: `auth.local.<domain>` on the LAN
name and `auth.<domain>` publicly (measured 2026-09-10). So this one value decides where logins on
both hostnames go.

The public name works from either side. The LAN name would send a public login to a host that a
browser off the LAN cannot resolve. The cost is that a LAN login goes through Cloudflare, so an edge
outage takes it out.

The API server trusts both Authelia issuers, so the issuer choice cannot lock you out of the API.
`k3s_oidc_issuer_urls` (`hosts/components/k3s-server/component.yml`) lists both. An
`AuthenticationConfiguration` file is the only way the API server accepts more than one issuer. The
`--oidc-*` flags take exactly one and cannot be combined with the file.

## The callback is NOT pinned, and that is the working state

`headlamp_k8s_oidc_callback_url` is empty, so Headlamp derives the `redirect_uri` from each request
(`getOidcCallbackURL` reads the request host and `X-Forwarded-Proto`). One instance then serves both
hostnames. The Authelia client registers both URIs to match.

## Why the switch replaces the ServiceAccount identity

The Deployment has two alternative argument sets. With OIDC on, the `-oidc-*` flags render and
`-unsafe-use-service-account-token` is gone. Headlamp accepts both at once, and the result is that
the ServiceAccount still authorises every API call behind a sign-in button. The builder therefore
chooses one set and never appends.

`automountServiceAccountToken` stays true without that flag. `-in-cluster` reads the API server
address and the cluster CA from the same mount, and Headlamp errors without it.

## Why the client secret is an env var, and why `openid` is omitted

`headlamp_oidc_client_secret` is the plaintext. The role renders it into the `headlamp-oidc` Secret,
and Headlamp reads it as `HEADLAMP_CONFIG_OIDC_CLIENT_SECRET`.
`headlamp_oidc_client_secret_hash` is the pbkdf2 digest in Authelia's config. The secret is an env
var and not a flag because arguments are part of the pod spec, and the cluster's read-only
ServiceAccount can read Deployments.

`headlamp_k8s_oidc_scopes` omits `openid` because Headlamp adds it itself
(`backend/cmd/headlamp.go` at v0.45.0), so listing it sends it twice.

## Plugins

- **The image bundles the Prometheus plugin.** `GET /plugins` on the live pod lists it as
  `static-plugins/prometheus (shipped)`. Read that endpoint before you add a plugin. A plugin's
  README does not say which image bundles it.
- **Extra plugins are one entry each in `headlamp_k8s_plugins`:** name, version, sha256, and
  `asset_prefix` where the release needs one. The `fetch-plugins` init container in `builder.py`
  renders only when the list has entries. It downloads each `headlamp-k8s/plugins` release tarball
  at pod start, checks the digest and unpacks it into the `/headlamp/plugins` emptyDir. A bad digest
  or an unreachable GitHub fails the pod, so the dashboard never starts without its plugins.
- **A plugin bump is finished by hand.** The `headlamp plugins` regex manager in `renovate.json`
  tracks each version. Its `packageRule` keeps the PR manual because upstream publishes no sha256.
  The comment in the role's defaults has the commands.
- **Asset names differ between plugins.** Prometheus publishes `prometheus-<version>.tar.gz`, and
  Flux publishes `headlamp-k8s-flux-<version>.tar.gz`. `asset_prefix` carries the difference, so a
  Renovate version bump rewrites the whole URL.
- **The Flux plugin reads through `view`.** Flux's `flux-view-flux-system` role adds its
  `*.toolkit.fluxcd.io` groups to `view`, read-only
  (`tests/k8s/rbac/test_aggregated_clusterroles.py` pins it). `headlamp-cluster-read` grants
  `customresourcedefinitions`, which the plugin reads to decide whether Flux is installed. No
  `headlamp_k8s_crd_api_groups` entry is needed. The plugin's sync, suspend and resume buttons fail
  as Forbidden, which is intended: writes to Flux go through git.

## Prometheus charts

- **The path to Prometheus.** The plugin finds Prometheus by the `headlamp-prometheus: "true"` label
  on the Service in `k8s/roles/observability/`, and queries it through the API server's service
  proxy. `k8s/roles/headlamp/builder.py:prometheus_proxy_rbac` writes a Role in `observability`
  that grants `get` on `services/proxy` for `prometheus:9090` only. The API server makes the network
  hop, so `netpol_baseline_obs_node_cidrs` admits it and nothing on the headlamp pod does.
- **Empty charts with no error** mean the label, the Service name and port, and the Role's
  `resourceNames` disagree. No test checks that they agree.
- **Charts are off per browser.** The "Show Prometheus metrics" button on a workload's detail page
  turns them on. The browser stores the choice, so the repo cannot pre-enable it.
- **CPU, network and filesystem charts read `No Data`, and memory works.** The plugin hardcodes
  `rate(...[1m])` for the pod counters, and the `kubernetes-cadvisor` job scrapes once a minute, so the
  window holds one sample. Measured 2026-09-06: `[1m]` returned no series for the headlamp pod, and
  `[2m]` and `[5m]` returned one. A 30s scrape interval would fix it, at 357 more samples a second
  and about a fifth less retention.

## The negative self-test and the deferred observability RBAC

The `headlamp-verify` Job proves that headlamp's `networkpolicy.yaml` fences it: a pod that is not
Traefik must FAIL to reach headlamp. `k8s/roles/headlamp/builder.py:verify` builds the Job, and it
runs `files/headlamp_verify.py`.

- Traefik's port must answer. This control shows that a failure comes from the policy and not from
  DNS or a dead pod.
- Headlamp's port must refuse. The pod carries `app: headlamp-verify`, which headlamp's fence must
  never admit, so the builder keeps that name out of headlamp's `netpol_from`.
- The Job spec embeds a digest of headlamp's rendered NetworkPolicy and Deployment, so an edit to
  either makes Flux run the Job again.

`k8s/roles/headlamp/tests/test_headlamp_verify.py` holds both addresses the Job dials and checks
that headlamp's fence does not admit the pod.
`scripts/renderer/tests/manifests/test_renderer_job_census.py::test_the_live_bundle_passes_every_row`
runs the Job census over the Job.

The observability RBAC is the `headlamp-deferred` document. The renderer emits
`rbac-observability.yaml` into `headlamp-deferred`, whose Kustomization depends on `headlamp` and on
`observability`.

The session length, `headlamp_k8s_session_ttl`, is under
*A login lasts 18 hours, and the `id_token` is what sets it*.
