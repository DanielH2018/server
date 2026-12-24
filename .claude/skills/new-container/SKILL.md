---
name: new-container
description: Add a new DOCKER service for daniel-pi — a `pi-compose` service in the Pi's host package, which is a `compose_services` entry plus a service tree under hosts/components/pi-compose/services/. New cluster services go to k8s/roles/ instead; this skill does not scaffold those.
allowed-tools: Read, Write, Edit, Glob, Bash, WebFetch, WebSearch
---

> This skill applies only to `daniel-pi` (LAN-only utilities, WireGuard), the one Docker host:
> daniel-box and daniel-server have no Docker. A cluster service, which is nearly every new
> service, uses the `new-k8s-service` skill. Root `CLAUDE.md` → *Project Overview* says where a
> new service goes.

The Pi's Docker services are one Compose project, `homelab`, which the `homelab-daniel-pi`
host package installs and `homelab-compose.service` runs.
`docs/deploy/host-packages.md` has the package mechanics, and
`hosts/components/pi-compose/CLAUDE.md` has the project's contract.

**First, ask:** is this an existing image pulled from a registry, or a custom build? Every Pi
service pulls a digest-pinned image, and no service has built one through the package. For a
custom build, propose a k3s workload instead, whose image the cluster's image-builder builds.

**If the service is an existing well-known project**, start from its official
`docker-compose.yml` (fetch the raw file, e.g. from `raw.githubusercontent.com`) and adapt it
to the conventions below.

Gather from the user (or infer from context):
1. Service name (lowercase, hyphenated)
2. Docker image, tag and digest
3. Ports to expose (if any)
4. Directories the service must persist
5. Any secret it reads
6. Confirm the target host is `daniel-pi`. If the answer is `daniel-server` or `daniel-box`,
   stop and use `new-k8s-service`.

Then make these changes. `hosts/components/pi-compose/services/autoheal/` is the worked
example.

**`hosts/daniel-pi/vars.yml` → `compose_services`**
- Add `name`, `use_authelia: false`, `networks`, and `port` or `udp_port` if it publishes one.
  The template reads them as `container_item`.
- Never add the service to `containers_list` in `k8s/services.yml`, which lists cluster
  services only.

**`hosts/components/pi-compose/services/<name>/compose.yaml.j2`**
- Open with a `{#- … -#}` header that holds what a role's `CLAUDE.md` would have: what the
  service is for, and every non-obvious choice in the file.
- No shared macro serves a service tree. Write the `networks:`, `deploy.resources` and label
  blocks out, as `autoheal/` does.
- Pin the image as `tag@sha256:<digest>`; `render_lib/compose.py` refuses a bare tag.
- Set `restart: unless-stopped`, `cap_drop: [ALL]` and
  `security_opt: [no-new-privileges:true]`; `render_lib/compose.py` refuses a service without
  the last two unless it is allowlisted with a reason.
- Publish a UI port bound to `{{ server_ip }}`, the Pi's LAN IP, never `0.0.0.0`. The Pi has
  no Traefik in front of it, so a service carries no routing labels.
- Include a healthcheck if the image supports one. autoheal restarts any container whose
  healthcheck reports `unhealthy`, so the check must fail only when the service is broken.
- **Set `logging.options.tag` to the service's name**, as `autoheal/` does.
  homelab-log-forwarder drops a line with no tag, so the service's log never reaches Loki
  (`hosts/lib/tests/components/test_pi_log_forwarder_component.py::test_every_pi_container_tags_its_log_with_its_name_is_clean`).
- **A bind-mounted config file needs a hash label.** `up -d` recreates a container only when
  its compose definition changes, and Compose cannot see a mounted file's content. Ship the
  config as a package file beside the compose file and carry its sha256 in a label,
  `homelab.config-sha256={{ <name>_<stem>_sha256 }}`
  (`scripts/renderer/renderer_lib/host_compose.py`); without it an edit sits inert while the install reports green.

**`hosts/components/pi-compose/tmpfiles.d/homelab-compose.conf`**
- Add one `d` line for the service's project directory, `/home/ubuntu/server/containers/<name>`,
  and one for every relative bind source. The bind-source census fails a relative bind source
  with no line.

**A secret**
- Reference it in the compose file as `${<key>}`, add the key to `keys:` on the `compose.env`
  output in `hosts/components/pi-compose/component.yml`, and give the include `env_file:`.
- **Operator-only:** once the tree names the key, run `secret.py set <key>`, which prompts for
  the value and encrypts its file under `secrets/values/` for the Pi. Commit that file.

**Check before committing**
- `uv run python scripts/validate/render_templates.py -v` renders every `compose_services`
  entry and runs the compose checks.
- `uv run pytest hosts/lib/tests hosts/tests/pi/test_pi_service_lists_census.py` runs
  the package and service-list censuses.

**Landing.** Merge the PR. The builder publishes the next `homelab-daniel-pi` version, the Pi's
updater installs it, and `homelab-compose.service` brings the service up. `land.sh` waits for
the Pi's applied SHA. Afterwards, check the container with
`uv run python scripts/diagnostics/probe.py health <name> --docker`.
