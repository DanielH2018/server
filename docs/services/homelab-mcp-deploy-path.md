# homelab-mcp — how the image, the route and the rollout reach the cluster

The role's operating rules are `k8s/roles/homelab-mcp/CLAUDE.md`. This page holds the deploy mechanics and the outage that shaped the health route, kept off the file the inject hook loads on every touch of the role.

## The tool groups

The server has 20 `@mcp.tool()` functions in `files/app.py`, all read-only, in these groups:

- **Cluster API**, through the role's narrow RBAC identity (`k8s/roles/homelab-mcp/builder.py:rbac`): `list_pods`, `workload_status`, `list_nodes`, `pod_logs`.
- **Observability**: `query_metric`, `query_logs`, `scrape_targets`, `service_health`, `host_overview`, `top_containers`, `disk_health`, `cert_expiry`.
- **Containers**: `list_containers`, `container_status`, `container_logs`.
- **Home Assistant**: `ha_state`.
- **Claude Code telemetry**: `claude_code_usage`, `claude_code_events`.
- **Repository source**: `read_file`, `list_files`, over the node's checkout.

## The image build and rollout

Flux's render pulls `ghcr.io/danielh2018/homelab-mcp:<content tag>`, with `imagePullPolicy: IfNotPresent`. The role's defaults name it through `k8s_ghcr_pull_host`. The `images` job of `promote` builds the image from `templates/Dockerfile.j2` and the role's `files/`.

The `images` job of `promote` (`scripts/deploy_tools/ci_images.py`) builds the image and pushes it to GHCR. The renderer writes the build context to `DIR/images/homelab-mcp/` and its content tag to `DIR/images/tags.json`, and the Deployment's ref reads the same tag. The role's `manifests_rollout: homelab-mcp` names the Deployment that the Kustomization's `wait` holds and that the renderer stamps the restart checksum on.

`k8s_autodeploy: true` gates no apply, because Flux applies every merged change. It still decides whether Renovate automerges the image bump.

The Deployment is stateless, with `RollingUpdate` and one replica. The default surge starts the new pod before the old one stops, so a roll keeps one pod serving.

Flux applies the role from its `containers_list` entry in `k8s/services.yml`. Nothing applies it by hand, and a merged change reaches the cluster when `promote` publishes and verifies the next bundle. Its Kustomization's `dependsOn` names no other role, because the role renders no route.

## Why the health route is a separate router

The `blackbox-extra` job's `http_body_ok` probe of `mcp.local/health` must prove the edge ROUTES, so it matches the body, which is the bare string `ok`.

A probe once tested `/mcp` with no bearer and accepted the 404 that matches no router. That 404 is byte-identical to what a router-less edge returns for every host, so the probe read green through the 3.5-hour outage of #1322 (#1341). The `homelab-mcp-probe` router, LAN-only and exact on `/health`, replaced it.
