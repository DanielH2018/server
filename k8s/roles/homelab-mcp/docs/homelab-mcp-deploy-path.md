# Homelab MCP Server Deploys

The homelab MCP server gives Claude read-only tools over the cluster, its metrics and logs, and the
repo. It runs as one stateless pod, and Flux applies it after `promote` publishes the bundle.
`k8s/roles/homelab-mcp/CLAUDE.md` holds the rules for editing the role.

## The tool groups

The server has 15 `@mcp.tool()` functions in `files/app.py`, all read-only:

- **Cluster API**, through the role's narrow RBAC identity
  (`k8s/roles/homelab-mcp/builder.py:rbac`): `list_pods`, `workload_status`, `list_nodes`,
  `pod_logs`.
- **Observability:** `query_metric`, `query_logs`, `scrape_targets`, `host_overview`,
  `top_containers`, `disk_health`.
- **Home Assistant:** `ha_state`.
- **Claude Code telemetry:** `claude_code_usage`, `claude_code_events`.
- **Repository source:** `read_file`, `list_files`, over the node's checkout.

## The image build and rollout

- The `images` job of `promote` (`scripts/deploy_tools/ci_images.py`) builds the image from
  `templates/Dockerfile.j2`, which holds the base and the pip packages, and pushes it to GHCR.
- The server's code reaches the pod as a ConfigMap mounted at `/app`
  (`k8s/roles/homelab-mcp/builder.py:script_configmap`), so a code edit builds no image.
- The renderer writes the build context to `DIR/images/homelab-mcp/` and its content tag to
  `DIR/images/tags.json`. The Deployment's ref reads the same tag:
  `ghcr.io/danielh2018/homelab-mcp:<content tag>`, with `imagePullPolicy: IfNotPresent`.
- Flux applies the role from its `containers_list` entry in `k8s/services.yml`. A merged change
  reaches the cluster when `promote` publishes and verifies the next bundle. The Kustomization's
  `dependsOn` names no other role, because the role renders no route.
- The Kustomization's `wait` holds the rollout, and the renderer stamps the restart checksum on the
  Deployment.
- The Deployment has one replica and `RollingUpdate`. The default surge starts the new pod before
  the old one stops, so a roll keeps one pod serving.
- `k8s_autodeploy: true` gates no apply. It decides whether Renovate automerges the image bump.

## Why the health route is a separate router

The `blackbox-extra` job's `http_body_ok` probe of `mcp.local/health` must prove that the edge
routes, so it matches the body, which is the bare string `ok`. The `homelab-mcp-probe` router serves
it: LAN only, and exact on `/health`.

## Why it works this way

- **2026-09-06.** A status code cannot prove routing. A probe of `/mcp` with no bearer token
  accepted a 404 that matched no router. An edge with no routers returns the same 404 for every
  host, so the probe read green through a 3.5-hour outage.
