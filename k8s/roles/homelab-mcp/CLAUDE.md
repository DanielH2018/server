# homelab-mcp — the read-only MCP server backing Claude's cluster tools

Serves the 15 `@mcp.tool()` functions in `files/app.py`, all read-only.
`k8s/roles/homelab-mcp/docs/homelab-mcp-deploy-path.md`, *The tool groups*, names them. See repo-root
`CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=homelab-mcp` gates the rollout
- **Image:** `ghcr.io/danielh2018/homelab-mcp` (built here)
- **Route:** `mcp.local.<domain>` (no browser page, LAN only), no Authelia
- **Claims:** none (no PVC)
<!-- /generated_from -->

## Edit the app in `files/`, the image in `Dockerfile.j2` and the manifests in `builder.py`

- App: `files/app.py`, `files/safe_reads.py` (tests in `tests/`), the shared
  `scripts/lib/obs_api.py` · Image:
  `templates/Dockerfile.j2` · Manifests: `builder.py`, whose `rbac` holds the RBAC.

## A tool is a plain `def`, because an `async def` tool runs on the event loop and must not block

- **Every tool is a plain `def`, and the MCP SDK runs each call in a worker thread.** mcp
  2.x hands a sync tool to `anyio.to_thread.run_sync`, so a slow Prometheus, Loki or
  Kubernetes read leaves the event loop serving other requests
  (`k8s/roles/homelab-mcp/tests/test_tools_off_the_loop.py::test_a_tool_waits_on_its_backend_off_the_event_loop`).
  A tool written as `async def` runs on the loop itself, so its body must not block.

## A tool raises `ToolRefused` to tell the client why, and any other exception stays hidden

- **The client reads a `ToolRefused` message, so write it for the caller.**
  `k8s/roles/homelab-mcp/files/refusing_server.py:RefusingServer` turns
  `k8s/roles/homelab-mcp/files/safe_reads.py:ToolRefused` into the SDK's `ToolError`. For any
  other exception, a bare `ValueError` included, the client gets only the tool's name and the
  pod logs a traceback
  (`k8s/roles/homelab-mcp/tests/test_tools_off_the_loop.py::test_a_malformed_backend_answer_tells_the_client_only_the_tool_name`).

## A module the server imports ships by its import, and an edit to one rolls the pod without a build

- `k8s/roles/homelab-mcp/builder.py:script_configmap` puts `app.py` and each module it imports in
  the `homelab-mcp-script` ConfigMap, which the pod mounts at `/app`. `role_scripts` reads the list
  from the imports, unrendered, because `app.py` embeds PromQL whose `{{...}}` braces a Jinja
  render would eat. The image holds the base and the pip packages alone, so a new pip package goes
  in `templates/Dockerfile.j2` and in the builder's `image_packages`. The render fails on an import
  that neither holds
  (`scripts/lib/tests/script_census/test_import_closure.py::test_an_import_that_would_not_ship_is_refused`).
- **vault-mcp's image carries `files/safe_reads.py` too**, for `allowed_hosts_and_origins`,
  and `files/refusing_server.py` (`k8s/roles/vault-mcp/defaults/main.yml:image_builder_builds`).
  An edit to either rolls this pod and rebuilds vault-mcp's image.
- **Every Prometheus and Loki read goes through `obs_api`**, the client probe.py and
  postflight share (`scripts/lib/obs_api.py`). The pod holds it flat at `/app/obs_api.py`, so it
  stays stdlib-only with no first-party import;
  `scripts/lib/tests/utils/test_obs_api.py` imports it with `scripts/` off the path. A merged
  edit to it alone moves homelab-mcp's restart checksum, and the next promotion rolls the pod.
- The `image_builder_dockerfile` path in `defaults/main.yml` comes from `role_file()`. The render
  context resolves it against this role before image-builder reads it, so it names this role's
  file even though image-builder's defaults sit under the build.

## Keep the `homelab-mcp-probe` router an exact Path on /health; the bearer token stays in the gate Secret

- **No IngressRoute** — routed through the k8s edge's file-provider gate Secret (`k8s/roles/traefik/builder_lib/configs.py:livesync_gate`)
  instead, so its bearer token stays out of CRD objects the readonly kubeconfig can list.
  **Two routers there, not one.** `homelab-mcp-local` carries the bearer predicate and serves
  everything; `homelab-mcp-probe` is LAN-only, matches the single exact `Path(`/health`)`, and
  requires no token — `_BearerAuth` in `files/app.py` exempts that path, and it returns the bare
  string `ok`. It exists so the `blackbox-extra` job's `http_body_ok` probe of
  `mcp.local/health` can prove the edge ROUTES, matching the body
  (`k8s/roles/homelab-mcp/docs/homelab-mcp-deploy-path.md` has the outage behind it).
  Changing that router to a PathPrefix would open more than `/health`; a test asserts it stays an exact Path.

## The pod is pinned to daniel-box, so a cordoned or down node leaves it Pending

- **Pinned to `k8s_primary_node` (daniel-box), not preferred.** `read_file` and `list_files`
  serve the node's checkout of `k8s/`, `estate/` and `tests/` through read-only hostPath
  mounts under `/srv/homelab-src` (`homelab_mcp_source_dirs`). daniel-box's
  `checkout-sync` keeps that checkout at the newest green master commit. A cordoned or down
  daniel-box leaves the pod Pending
  (`tests/services/apps/test_homelab_mcp_source_mounts.py`).

## A token rotation crosses two Kustomizations, and bearer calls fail until both apply

- **The token Secret substitutes from `homelab-cluster-vars`.** `homelab_mcp_token` and
  `claude_ha_token` are `${<key>}` placeholders in the published render. Flux substitutes the
  values from the `homelab-cluster-vars` Secret. The Kustomization depends on `cluster-vars`, so
  a rotated value is live before homelab-mcp reconciles, and the restart checksum rolls the
  pod. `docs/deploy/secret-rotation.md`, *Rotating a value the cluster reads*, has the steps.
- **A `homelab_mcp_token` rotation crosses two Kustomizations.** traefik's gate Secret
  matches the same token in the `homelab-mcp-local` router's `Authorization` header. One
  promotion carries both copies, but traefik's Kustomization applies the edge's copy and
  homelab-mcp's applies the pod's, each when it reconciles. Bearer calls fail until both
  have applied.
- **Secrets** (SOPS keys, not values): `homelab_mcp_token`, `claude_ha_token`.

## The RBAC is narrower than the shell's, and Flux prunes it when the builder drops a rule

- **RBAC:** `k8s/roles/homelab-mcp/builder.py:rbac` grants a dedicated `homelab-mcp` ServiceAccount
  `get`/`list` on pods, `pods/log`, nodes, deployments and daemonsets — no `watch`, no
  secrets, no exec. Deliberately narrower than the shell's own read-only ServiceAccount.
- **Flux prunes the cluster-scoped RBAC.** Flux prunes by its own inventory, which holds the `homelab-mcp-read`
  ClusterRole and ClusterRoleBinding,
  so dropping one from the builder's `rbac.yaml` deletes it live at the next promotion.
  Deleting the Kustomization deletes them too, because the tag takes the default deletion policy.
- Flux renders the pull of `ghcr.io/danielh2018/homelab-mcp:<content tag>`.
  `k8s/roles/homelab-mcp/docs/homelab-mcp-deploy-path.md` has the image build, the rollout and the
  Deployment shape.
