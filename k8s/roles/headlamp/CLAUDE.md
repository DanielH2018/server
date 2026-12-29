# headlamp — read-only Kubernetes dashboard

Headlamp, browsing the cluster with the built-in `view` ClusterRole plus a handful of CRD
groups it doesn't cover (`k8s/roles/headlamp/defaults/main.yml:headlamp_k8s_crd_api_groups`).
See repo-root `CLAUDE.md`.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=headlamp` gates the rollout
- **Images:** `ghcr.io/headlamp-k8s/headlamp` (`headlamp_k8s_image`), `alpine`
  (`k8s_alpine_image`)
- **Route:** `headlamp.<domain>` · `headlamp.local.<domain>`, Authelia one_factor
- **Claims:** none (no PVC)
<!-- /generated_from -->

## Edit the cluster identity and the Prometheus proxy Role in the builder, and the OIDC secret in the defaults

- Manifests: `k8s/roles/headlamp/builder.py`. Three carry a rule of their own.
  `k8s/roles/headlamp/builder.py:cluster_rbac` holds the cluster identity,
  `k8s/roles/headlamp/builder.py:prometheus_proxy_rbac` holds the Prometheus proxy Role, and
  `k8s/roles/headlamp/defaults/main.yml:render_secrets` holds the OIDC client secret.
- **A CRD group missing from `headlamp_k8s_crd_api_groups` degrades silently.** The UI loads and
  that resource list is just empty. `cluster_rbac` grants the built-in `view`
  ClusterRole plus the list (`traefik.io`, `metallb.io`, `longhorn.io`, `helm.cattle.io`,
  `k3s.cattle.io`, `upgrade.cattle.io`, `jobset.x-k8s.io`, `leaderworkerset.x-k8s.io`). The
  cluster has no CRD for the last two: the Workloads page asks for both, and it hides "not
  found" but not "forbidden". Flux's six groups stay off the list, because the vendored
  `flux-view-flux-system` aggregates them into `view`
  (`tests/k8s/rbac/test_aggregated_clusterroles.py` pins them).
- **The observability-namespace Prometheus proxy grant is deferred**: `builder.py:deferred`
  writes it, so the Kustomization `headlamp-deferred` applies it.

## Keep the ServiceAccount and the OIDC Group bound together in every binding

Each binding in the builder's `rbac.yaml` and `rbac-observability.yaml` names two
subjects: the ServiceAccount, and the `headlamp_k8s_oidc_group` Group. They are deliberately the same grant twice.

- **A binding the Group is missing from is an empty resource list**, behind a login that
  succeeded, with nothing logged. `test_headlamp_oidc_group_is_bound_wherever_the_serviceaccount_is`
  in `tests/k8s/rbac/test_k8s_manifests_rbac.py` is the guard; adding a fourth binding for
  the SA alone is what it exists to catch.
- **Keep the SA bound.** It is the fallback the other branch uses: with
  `headlamp_k8s_oidc_enabled: false`, `-unsafe-use-service-account-token` makes the pod browse
  as its own account and the Authelia forward-auth Middleware on the IngressRoute is the
  perimeter in front of it. The Prometheus proxy Role is the SA's.
- **The Group is what the dashboard uses under OIDC**, and `headlamp_k8s_oidc_group` is the API
  server's groups prefix plus the Authelia group, so it is not a free choice.
  `k8s/roles/headlamp/docs/headlamp-oidc-and-plugins.md`, *Why the dashboard uses the OIDC Group*, has why.

## OIDC is on: never flip it, and verify a changed value by logging in, not by a healthy pod

`headlamp_k8s_oidc_enabled: true`, on three live pieces: the API server's
trust in Authelia (`hosts/components/k3s-server/`), the Authelia client, and these defaults.
`k8s/roles/headlamp/docs/headlamp-oidc-and-plugins.md` has the measurements behind each rule.

- **This switch is not independently safe to flip.** It depends on state in the `homelab-daniel-box`
  package (`hosts/components/k3s-server/`), which the k8s deploy play never runs. Turning
  it on without that trust leaves a dashboard that logs in and Forbids every call; if the trust
  is ever removed, turn this off in the same change.
- **On REPLACES the ServiceAccount identity, it does not add to it.** The Deployment branches
  between the two argument sets, because Headlamp accepts both at once and then authorises
  every call as the SA behind a sign-in button.
- **A wrong value fails silently.** A bad issuer leaves the API server up and rejecting only
  OIDC logins. Verify a change here by logging in, not by a healthy pod.
- **Three values must agree across three places**, and no disagreement errors: the client id
  (here, Authelia's client, and each issuer's `audiences` in the API server's auth
  config), the issuer URL (here, and one of that config's `jwt` issuers), and the group
  (`headlamp_k8s_oidc_group`, and that config's groups prefix plus the Authelia group).
  ENFORCED: `hosts/tests/k3s/test_k3s_oidc_trusts_authelia.py`.
- **The issuer is the PUBLIC name**, `auth.<domain>`, one value for both hostnames. The API
  server trusts both Authelia issuers (`k3s_oidc_issuer_urls`), so the choice is not a lockout.
- **The callback is NOT pinned, and that is the working state.**
  `headlamp_k8s_oidc_callback_url` stays empty, because pinning it sends every login to one
  hostname's callback.
- **The client secret is one credential in two forms** — `headlamp_oidc_client_secret` and
  `headlamp_oidc_client_secret_hash`. Rotate them together.
- **`headlamp_k8s_oidc_scopes` omits `openid` on purpose**; Headlamp prepends it. `groups` is
  the scope that carries the RBAC subject.

## Read GET /plugins before adding a plugin; the Prometheus charts reading No Data is known

`k8s/roles/headlamp/docs/headlamp-oidc-and-plugins.md` is the full account. Three rules stay here:

- **The image bundles the Prometheus plugin.** Read `GET /plugins` on the live pod before
  adding one; the first cut of this role installed a second copy of a plugin already shipped.
- **Extra plugins are one entry each in `headlamp_k8s_plugins`** (name, version, sha256,
  optional `asset_prefix`). Flux is the one entry; its writes fail as Forbidden by design. A
  bad digest or an unreachable GitHub fails the pod rather than starting a plugin-less dashboard.
- **The Prometheus charts read `No Data` for CPU, network and filesystem; memory works.** The
  plugin's `rate(...[1m])` meets a 1m cadvisor scrape. Charts are off per browser; no IaC can
  pre-enable them.

## Flux applies the role with a negative self-test; the observability RBAC is the `headlamp-deferred` document

- Flux applies the role (its entry is in `k8s/services.yml`). Renovate may automerge its image
  bumps (`k8s_autodeploy: true`): it is a stateless RollingUpdate Deployment with a
  readinessProbe and a digest-pinned image.
- The `headlamp-verify` Job, `k8s/roles/headlamp/builder.py:verify`, is a **negative** self-test: it must FAIL to
  reach headlamp from a non-traefik pod, proving the builder's `networkpolicy.yaml` fences it.
- **The pod reaches the Kubernetes API, DNS and the internet, and no other private address**,
  through the `headlamp-egress` policy
  (`tests/k8s/edge/test_app_egress.py::test_the_named_pods_are_dns_and_the_apps_it_dials`).
  The internet carries the public OIDC issuer and the plugin download. The policy has a file of
  its own, `networkpolicy-egress.yaml`, so a change to it does not rerun `headlamp-verify`.
- The observability RBAC is the `headlamp-deferred` document, which depends on `headlamp` and
  `observability`.
- `k8s/roles/headlamp/docs/headlamp-oidc-and-plugins.md`, *The negative self-test and the deferred
  observability RBAC*, has the rest, including `headlamp_k8s_session_ttl`.
