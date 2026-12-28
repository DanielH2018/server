# longhorn-ui — the door in front of the upstream Longhorn UI

Route-only role. Longhorn itself (namespace, Deployments, Services) is the `longhorn` role's
vendored upstream manifest (`k8s/roles/longhorn/files/upstream/longhorn.yaml`), which
Flux applies — this role adds only the two IngressRoutes and an `ExternalName` Service that names
the upstream `longhorn-frontend` Service (`k8s/roles/longhorn-ui/builder.py:manifests`).

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=longhorn-ui` gates the rollout
- **Route:** `longhorn.local.<domain>` (LAN only), Authelia two_factor
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Its render.** Three facts shape it:
  - The routes and the Service live in `k8s_namespace`, where the route finds the Middlewares and the
    TLSOption the traefik and authelia roles write. Traefik does not watch
    `k8s_longhorn_namespace`, so a route written there answers 404.
  - Traefik follows the alias because its static config sets
    `allowExternalNameServices`
    (`tests/services/traefik/test_traefik_watched_namespaces.py::test_the_longhorn_ui_alias_is_followed`).
  - The role has no Deployment to roll. The Kustomization's `wait` checks only that the routes
    and the Service applied.
- **The page's route matches a request with no `Origin` header, or with its own origin.** Any
  other value gets Traefik's 404, a WebSocket upgrade included
  (`scripts/renderer/builders/edge.py:same_origin_clause`).
- **`longhorn-ui-monitoring` is homepage's read.** It admits `GET /v1/nodes` from the pod range
  with no sign-in (`k8s/roles/longhorn-ui/builder.py:nodes_read_route`). Keep its match to that
  one method and exact path, because `/v1` is the manager's whole API.
- **A bad route change** (auth dropped, wrong Service targeted) is a platform-class exposure
  risk even though this role has no workload to roll back. Flux applies every merged change
  on the next promotion, so review is the gate. `k8s_autodeploy: false` stays in
  `defaults/main.yml` with its reason, but it gates nothing here: the flag only holds back
  Renovate's automerge, and the role has no image for Renovate to bump.

## Editing

- Routes and Service: `k8s/roles/longhorn-ui/builder.py` (`docs/deploy/homelab-render.md`,
  *A role's builder*).
