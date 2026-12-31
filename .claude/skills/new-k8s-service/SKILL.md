---
name: new-k8s-service
description: Add a new k3s workload to this homelab — the role skeleton, the containers_list entry and how its deploy ordering is derived automatically, secrets, and the first deploy. Use when adding any service to the cluster, or when a new role deploys nothing and you need to know what was missed.
allowed-tools: Read, Write, Edit, Grep, Glob, Bash
---

# Adding a k3s service

A new service belongs in `k8s/roles/<name>/` unless it must run on `daniel-pi0`. No host runs
Docker, so a Compose file deploys nothing. A service for the Pi is a component under
`hosts/components/` that `hosts/daniel-pi0/package.yml:components` lists, as
`hosts/components/pi-wireguard/` is.

## 1. The role — scaffold it, do not copy a sibling

```bash
uv run python scripts/dev/new_k8s_service.py <name> \
    --image <repo:tag@sha256:digest> --port <port> --uid <the image's own uid> \
    (--public | --home-only | --no-route) \
    [--authelia one_factor|two_factor | --auth-exempt REASON] [--strategy Recreate]
```

**Ask the operator who reaches the service: public, or home network only.** The scaffolder has no
default and stops without an answer. `--public` routes the `.local.` name and the public one.
`--home-only` writes `public_route: false` on the entry, which renders the `.local.` name alone, and
remote use then goes through WireGuard. `--no-route` is for a service with no web page. An entry
written by hand stays public unless it sets `public_route: false`.

That appends the `containers_list` entry and writes `builder.py`, whose `manifests(ctx)`
returns the role's Deployment and the Service and routes of its entry
(`docs/adr/0046-python-builders-render-the-cluster-manifests.md`). The role has no `tasks/`
and no manifest template. Beside the builder go a `defaults/main.yml` holding the image pin,
Renovate stance, resources and uid, and a `CLAUDE.md`. It then runs the role-glance generator
over the new doc. Its output renders clean through `prek run --all-files` with no hand edits
(`scripts/dev/tests/repo_tools/test_new_k8s_service.py::test_the_builder_writes_each_shared_default_the_entry_earns`).
The script refuses an `--image` that lacks a tag or a digest, because the
`every-external-image-pin-carries-a-digest` census row refuses a tag alone
(`scripts/dev/new_k8s_service.py:image_pin`).

**An image another role also runs is pinned once, in `k8s/vars.yml`.** Read that key in the
builder, or move the other role's pin there. A second pin of one image fails
`tests/repo/census_rows/test_shared_values_have_one_home.py::test_no_image_has_two_homes_is_clean`.

**Each image pin is a row in Renovate's expected-dependency table.** The PR's
`renovate config validator` job runs Renovate's own extract and fails until
`scripts/validate/renovate_expected_deps.tsv` lists every dep the new defaults pin. The failure
prints the missing rows and the `scripts/validate/renovate_extract.py` `write` command that
regenerates the table from the report. To check before pushing, run
`scripts/validate/renovate_config.sh extract` from the repository root. When the script stops
on `EBADENGINE`, the Node on `PATH` is older than Renovate supports. Rerun it under a Node
inside npm's `Required` range, such as
`fnm exec --using=<version> -- scripts/validate/renovate_config.sh extract`.

**Do not copy a sibling.** A sibling's files carry its narration, and that narration goes
stale. Read the generated files before you extend them; the TODOs in the CLAUDE.md are the
parts only you can write. `k8s/roles/karma/builder.py` is a worked example of a builder that
grew past the scaffold.

**Extend the builder from the shared shapes.** `docs/deploy/homelab-render.md`, *A role's
builder*, has the contract.

- Take each shared shape from `scripts/renderer/builders/`: `workload.py` for the pod-spec
  shell, the container security context and resources, `edge.py` for the Service,
  IngressRoutes, monitoring route and caller fence of the entry. A verify Job, which the
  builder's `verify(ctx)` returns (`k8s/roles/sonarr/builder.py`), comes from
  `scripts/renderer/renderer_lib/digest_job.py`. A shape the
  library lacks is added there, with a guard over the rendered objects among the fleet guards
  of `tests/k8s/` (`tests/k8s/rendered_properties/` holds the property rows).
- Return `service.yaml` and `ingressroute.yaml` from `manifests` when the entry carries a
  `port` or a `hostname`. The render refuses a builder that leaves one out.
- Keep a config file or a script as a template under `templates/config/`, and embed it with
  `scripts/renderer/builders/payload.py:payload`.
- Read a secret from `ctx` and interpolate it in an f-string. It arrives as a
  `scripts/renderer/builders/secret_ref.py:SecretRef`, and any other operation fails the render.
  `scripts/renderer/builders/isolation.py:run_builder` also fails it when the text holding
  the secret is transformed: it builds the role twice with other tokens in place of the
  secrets and refuses a role whose two builds ship different text.
- A large builder splits into parts under `builder_lib/`, as
  `k8s/roles/observability/builder.py` does.
- In a test, pass `tests/_k8s_render.py:render_role_template` the file's name, such as
  `deployment.yaml`.

**The Service and the route are the shared shapes.** `edge.default_service` reads the name and
port off the `containers_list` entry. A Service needing a named port or a sidecar's port says
so on the entry, with `service_port_name` or `service_extra_ports`. `edge.default_ingressroutes`
reads the name, `hostname`, `port`, `auth_tier` and `auth_exempt` off the entry, and its
keyword arguments add a middleware or a rate limit. Anything beyond that, such as a selector
that differs from the name or a LoadBalancer, is a Service the builder writes itself with
`edge.service`.

**The scaffolder writes no PVC, Secret or NetworkPolicy.** Each is a decision about the
service. A PVC is a `k8s_claims` entry and a Secret a `render_secrets` entry in
`defaults/main.yml`, and the renderer writes each file. A NetworkPolicy is another file that
`manifests` returns, from `edge.networkpolicy` for its callers and from `edge.egress` for what it
can dial.

**The namespace baseline fences every pod in `homelab` and `observability`**, and admits
Traefik and Prometheus to it. For a tighter fence, label the pod `netpol-baseline-exempt: "true"`,
give the role its own NetworkPolicy and add the workload to
`netpol_baseline_exempt_workloads`; `tests/k8s/edge/test_netpol_baseline_labels.py` holds the two
equal.

**A Deployment is one `workload.deployment` call, which the scaffolder already writes.** It
spreads `workload.spec_shell(strategy)` into its `spec` argument and
`workload.pod_shell(priority_class, …)` into its `pod` argument; a DaemonSet calls
`pod_shell` only. Both required arguments are decisions, and their docstrings in
`scripts/renderer/builders/workload.py` say what each one costs: `strategy` is `Recreate` (a
downtime gap every deploy) exactly when the Deployment mounts a ReadWriteOnce claim, and
`RollingUpdate` otherwise, or a named exception in
`tests/k8s/workloads/test_deploy_strategy.py`; `priority_class` is one of
the tiers in `k8s/roles/cluster-base/builder.py:priority_classes`. The pod-level
`securityContext` goes through `pod_shell`'s `run_as_user`/`fs_group`/`non_root` arguments.
The container-level `securityContext` is `workload.hardened_security_context`, and the
container's resources are `workload.container_resources`. A claim's volume is
`workload.claim_volume`, a Secret is `payload.opaque_secret`, and an env entry that reads one is
`workload.secret_env`. The rows of
`tests/repo/_builder_shape_rows.py` refuse a field these shapes own written out by hand.

**Name every `volumes[].name` for the workload or component that owns it** — `sonarr-config`,
never `config` — so a mount reads unambiguously in a diff or a `kubectl describe`.
`tests/k8s/workloads/test_volume_names_descriptive.py` catches the half-finished rename: a mount with
no matching volume, a volume nothing mounts, or a name declared twice. No schema check can see those.

App config a builder embeds with `payload` goes in `templates/config/`, and static assets
in `files/`. `Dockerfile*` may sit in `templates/` directly.

**A role that builds its own image needs an operator step.** GHCR creates the new package
private, and no workload carries a pull secret. Tell the operator before the landing. After the
`images` job first pushes the name, the operator sets the package public (**operator-only**).
`k8s/roles/image-builder/CLAUDE.md` has the rule.

**Every role under `k8s/roles/` declares `k8s_autodeploy` and `k8s_autodeploy_reason` in
`defaults/main.yml`.** `lib.k8s_roles.k8s_autodeploy_denylist` derives the Renovate denylist
from those declarations. It raises on a role that declares nothing, so a missing stance fails
CI and refuses every unattended Renovate landing rather than defaulting to either answer. Declare `true` for an ordinary service whose image pin
Renovate bumps. Declare `false` for a role that deploys no workload of its own, or one an
unattended image bump could break, and say which in the reason — the reason is what makes the
stance reviewable. The scaffolder writes `true` unless you pass `--no-autodeploy`, and writes
a TODO in place of the reason:

```yaml
k8s_autodeploy: false
k8s_autodeploy_reason: "deploys no workload of its own — …"
```

**Every deployed role has a `CLAUDE.md` that opens with `## At a glance`, and the block under
that heading is generated.** The scaffolder writes the heading, the markers and the prose
skeleton, and runs the generator once. After any later change to the role's defaults,
templates or `containers_list` entry, the `regen-role-glance` prek hook re-runs
`scripts/docs/gen_role_glance.py` at commit time. It writes the deploy tag, image
repositories, route and claims between two `generated_from` markers and
leaves everything below them alone. When it rewrites a block it fails the commit once, so
stage the doc and commit again. `scripts/docs/tests/test_gen_role_glance.py` fails CI only
for a commit that skipped the hook. Put the reasoning
— why a claim is unbacked, what a route bypasses — in the bullets below the block, not in
the sources it reads.

## 2. The inventory entry — ordering is automatic, position is not

An entry carries only the keys `scripts/lib/container_entry.py:service_model` names, each
with its type. A key the model lacks fails the render with the key's name, so a new entry key
gets a line in that model in the same change.

The scaffolder appends the entry to `containers_list` in
`k8s/services.yml`, at the end
of the list but ahead of netpol-baseline. **The entry is born owned by Flux**, because Flux
applies every k8s entry, and no `owner` key marks it. netpol-baseline is ordered after every other entry, because it
is in `K8S_APPLIES_LAST`. Otherwise, where in the list doesn't matter: Flux applies each
service after the ones it depends on, and the renderer derives three edges
(`scripts/renderer/renderer_lib/ordering.py`) —

- a role that renders a `traefik.io/` object, such as its IngressRoute, gets an edge onto
  `traefik`,
- a gated entry, one with a `hostname` and no `auth_exempt`, gets one onto `authelia`, and
- each `K8S_APPLIES_LAST` role gets one onto the new entry.

If the new entry needs any other ordering constraint — crowdsec before traefik,
sonarr and radarr before configarr, dri-device-plugin before jellyfin — declare it
with `depends_on: [<name>]` on the entry rather than moving it in the list.

A routed entry answers on the public domain unless it carries `public_route: false`.

**A claim needs a backup choice on the entry.** `backup_claims` is a daily copy of a
home-critical entry's volume, `r2_backup_claims` a daily copy for an untiered entry whose data
nothing can re-derive, `weekly_backup_claims` a weekly one, and `no_backup_claims` none, with a
reason. The comment at the top of `k8s/services.yml` defines the four keys. Ask the operator when
the data cannot be made again.

A routed entry is gated unless it carries `auth_exempt: <reason>`, and a gated entry needs
`auth_tier: one_factor | two_factor` — the Authelia
policy for the service's LAN name, which the authelia role renders into its access_control
rules. A gated entry without a tier fails `validate/render_lib/k8s.py`
and the deploy. Pick `two_factor` for anything that acts on a stolen password alone (a shell,
a deploy trigger, a volume delete) and say why in the comment above the entry.

**A new role and the fence that admits it share a PR**, unless the role cannot get Ready without
the fence: an init container or a Job that waits for the target. netpol-baseline applies after the
new role is Ready, so the two would wait for each other and the promotion would roll back. In that
case ship the role at 0 replicas, then start it in the fence PR. A fence may only name a pod label
some rendered pod carries, so it cannot land first.

## 3. Secrets

Add it with the `add-secret` skill, never by editing its file with `sops`. Ship
it in a `render_secrets` entry in the role's `defaults/main.yml`, whose `string_data` maps each
Secret field to its SOPS key (`scripts/renderer/builders/role.py:declared_secret`). The
`add-secret` skill covers the rotation registry that has to be updated alongside.

To avoid **stale Secret keys**, read `.claude/rules/k8s-templates.md`, *Removing a key from a
Secret*, before you remove a key from a Secret a builder writes.

## 4. Deploy

**Flux applies the new role once its PR merges; no script deploys it by hand.**
To check the role before the merge, render every published tag the way `promote` does, then
check the bundle. `check-bundle` examines each tag `published-tags` lists, so a render of the
new role alone fails it for every tag the render left out:

```bash
uv run python scripts/deploy_tools/promote.py published-tags | sed 's/^/--role /' \
    | xargs uv run python scripts/renderer/homelab_render.py cluster --out out
uv run python scripts/deploy_tools/promote.py check-bundle out
```

Once the PR merges, `promote` publishes the next bundle and Flux applies the tag. Its
*Publishing and promotion* and *Verification* sections in `docs/deploy/flux-deploy-plane.md` say
what gates the apply. Limits specific to a *brand-new* service:

- The render proves the manifests are well-formed, not that the cluster admits them. Nothing
  before the merge verifies that a referenced PVC can be provisioned.
- A clean render says nothing about scheduling, PVC binding, probe or rollout behaviour.
  Those show only after Flux applies the tag. Gate it with
  `uv run python scripts/diagnostics/probe.py health <name>`.
- A routed service has no ingress probe until Flux applies `observability`, because the blackbox
  targets render in that role. A new routed entry changes that render, so the promotion that
  carries the entry applies both tags. A gate run before Prometheus loads the target skips the
  probe half with a note, so re-run the gate once `observability-verify` reads Ready.

`docs/deploy/deploying.md` has what each check before a merge catches.

**A role declaring `k8s_autodeploy: false` needs no step of its own.** The
`autodeploy-renovate-paths` prek hook writes the role's paths into renovate.json and fails the
commit once, so stage the file and commit again. The Renovate lander derives its list from the
checkout on each landing.

## 5. Verify the service, not just the pod

`probe.py health` proves the Deployment rolled out and nothing restarted in 180s. It cannot
see a broken UI behind a healthy pod, and an Authelia 302 fires in the middleware before the
backend is reached. Exercise the thing you added — the `homelab-ui` MCP server drives a real
browser against the LAN route, and `docs/claude/claude-tooling.md` covers it.
