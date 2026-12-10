---
name: new-k8s-service
description: Add a new k3s workload to this homelab — the role skeleton, the containers_list entry and how its deploy ordering is derived automatically, secrets, and the first deploy. Use when adding any service to the cluster, or when a new role deploys nothing and you need to know what was missed.
allowed-tools: Read, Write, Edit, Grep, Glob, Bash
---

# Adding a k3s service

A new service belongs in `k8s/roles/<name>/` unless it must run on `daniel-pi`
(LAN-only utilities, WireGuard; `hosts/daniel-pi/vars.yml:compose_services`).
`daniel-server` and `daniel-box` have no Docker at all (`hosts/daniel-server/package.yml:components`,
`hosts/daniel-box/package.yml:components`), so a Compose role there deploys nothing — for
the Pi, use the `new-container` skill instead.

## 1. The role — scaffold it, do not copy a sibling

```bash
uv run python scripts/dev/new_k8s_service.py <name> \
    --image <repo:tag> --port <port> --uid <the image's own uid> \
    [--authelia one_factor|two_factor | --auth-exempt REASON] [--no-route] [--strategy Recreate]
```

That appends the `containers_list` entry and writes `templates/deployment.yaml.j2`, the one
manifest the role ships. The role has no `tasks/`. Beside the template go a
`defaults/main.yml` holding the image pin, Renovate stance, resources and uid, and a
`CLAUDE.md`. It then runs the role-glance generator over the new doc. Its output renders clean through `prek run --all-files` with no hand edits.

**Each image pin is a row in Renovate's expected-dependency table.** The PR's
`renovate config validator` job runs Renovate's own extract and fails until
`scripts/validate/renovate_expected_deps.tsv` lists every dep the new defaults pin. The failure
prints the missing rows and the `scripts/validate/renovate_extract.py` `write` command that
regenerates the table from the report. To check before pushing, run
`scripts/validate/renovate_config.sh extract` from the repository root.

**Do not copy a sibling.** A sibling's files carry its narration, and that narration goes
stale. Read the generated files before you extend them; the TODOs in the CLAUDE.md are the
parts only you can write.

**The scaffolder writes a template role, and a role can render through a builder instead.**
`docs/adr/0046-python-builders-render-the-cluster-manifests.md` rules that Python builders
replace the manifest templates, one role at a time. A builder role has a `builder.py` beside
`defaults/` and no top-level manifest template. Its `manifests(ctx)` returns each manifest
file's documents as dicts, and `k8s/roles/karma/builder.py` is the worked example. To write a
role as a builder:

- Take each shared shape from `scripts/renderer/builders/`: `workload.py` for the pod-spec
  shell, the container security context and resources, `edge.py` for the Service,
  IngressRoutes, monitoring route and caller fence of the entry, and `job.py` for the pieces of a verify
  Job, which the builder's `verify(ctx)` returns. The builder names the ConfigMap and the Job
  itself, with `renderer.renderer_lib.digest8` (`digest_job` in `k8s/roles/sonarr/builder.py`),
  so the secret-use check gates the hash. The library holds the shapes a moved role uses. A shape it
  lacks is added there, beside the `k8s/templates/` macro it mirrors, with a case in
  `scripts/renderer/tests/builder/test_builder_shapes_match_templates.py`.
- Return `service.yaml` and `ingressroute.yaml` from `manifests` when the entry carries a
  `port` or a `hostname`. The render refuses a builder that leaves one out.
- Keep a config file or a script as a template under `templates/config/`, and embed it with
  `scripts/renderer/builders/payload.py:payload`.
- Read a secret from `ctx` and interpolate it in an f-string. It arrives as a
  `scripts/renderer/builders/secret.py:SecretRef`, and any other operation fails the render.
  `scripts/renderer/builders/secret_uses.py:refused_uses` also fails it when the text holding
  the secret is transformed, or passed to anything but a library shape.
- In a test, pass `tests/_k8s_render.py:render_role_template` the file's name, such as
  `deployment.yaml`, where a template role passes the template's.

`docs/deploy/homelab-render.md`, *A role's builder*, has the contract. The paragraphs below
describe a template role.

**No `service.yaml.j2` is written, and none is needed.** The renderer renders
`k8s/templates/service-default.yaml.j2` for a role that ships none, reading the
name and port off the `containers_list` entry. A Service needing a named port or a sidecar's
port says so on the entry, with `service_port_name` or `service_extra_ports`. Anything beyond
that — a selector that differs from the name, a LoadBalancer, a pinned clusterIP — means
writing the role its own `templates/service.yaml.j2`, which always wins over the default.
`k8s/templates/service.yml.j2`'s header lists every disqualifier and the role behind it.

**No `ingressroute.yaml.j2` is written either.** The renderer renders
`k8s/templates/ingressroute-default.yaml.j2` the same way, reading the name, `hostname`,
`port` and `auth_exempt` off the entry. A route needing anything the entry does not carry —
an extra middleware, a second hostname, `public=false`, a bypass prefix, a render condition —
means writing the role its own `templates/ingressroute.yaml.j2`; the macro header in
`k8s/templates/ingressroute.yml.j2` lists every parameter.

**The scaffolder writes no PVC, Secret or NetworkPolicy.** Each is a decision about the
service, so add the template by hand. The role passes no file list: the renderer renders
every top-level `templates/*.yaml.j2` it finds, so a new template ships by existing. Name a
Secret's template with `secret` in its basename (`secret.yaml.j2`), which
`tests/k8s/flux/test_derived_manifest_files.py` requires. A one-off Job's template ends
`-job.yaml.j2` and stays out of the render's file list.

**Two censuses a new role always joins**, which `prek` does not run and CI does — the
scaffolder names both when it finishes:

- `BORN_FENCED_ROLES` in `tests/k8s/edge/test_netpol_baseline_labels.py`, with the sentence
  saying why Traefik is the pod's only caller. A service that dials out drops the
  `netpol-baseline: enforced` pod label and gets its own NetworkPolicy instead.
- `ROLES_WITH_A_DEFAULT_SERVICE` in `tests/k8s/workloads/test_shared_manifest_defaults.py`, and
  `ROLES_WITH_A_DEFAULT_INGRESSROUTE` beside it for a routed role.

The new role moves the Renovate stance docs fragment. The `regen-doc-fragments` prek hook
rewrites it on your commit and fails once, so stage what it wrote and commit again.

**The pod-spec shell comes from two shared macros, which the scaffolder already calls.** A
Deployment template calls `spec_shell(strategy)` under `spec:` and `pod_shell(priority_class,
…)` under `spec.template.spec:`, both from `k8s/templates/workload-shell.yml.j2`; a
DaemonSet calls `pod_shell` only. Both required arguments are decisions, and the file's
docstring says what each one costs: `strategy` is `Recreate` (a downtime gap every deploy,
allowlisted with its reason in `tests/k8s/workloads/test_deploy_strategy.py`) or
`RollingUpdate`; `priority_class` is one of the tiers in
`k8s/roles/cluster-base/builder.py:priority_classes`. The pod-level `securityContext` goes
through the macro's `run_as_user`/`fs_group`/`non_root` arguments — a pod that needs sysctls
or supplementalGroups writes the whole block itself and passes none of them. ENFORCED by
the `workload-shell-comes-from-the-macros` row of `tests/repo/census_rows/test_census_rows_roles.py`, which refuses an owned field
written out by hand. The container-level `securityContext` is `hardened_security_context`
from `security-context.yml.j2`. A CronJob's containers sit one level deeper, under
`jobTemplate`, and take the 14-space twins `job_hardened_security_context` and
`job_container_resources` instead.

**Name every `volumes[].name` for the workload or component that owns it** — `sonarr-config`,
never `config` — so a mount reads unambiguously in a diff or a `kubectl describe`. ENFORCED by
`tests/k8s/workloads/test_volume_names_descriptive.py`, which also catches the half-finished rename
(a `volumeMounts` entry with no matching volume) that no schema check can see.

`templates/` is for **manifests only**: `validate/render_lib/k8s.py` renders every `*.j2` there
and parses it as YAML. App config a manifest embeds via `lookup()` goes in `templates/config/`,
static assets in `files/`. `Dockerfile*` is exempt and may sit in `templates/` directly.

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

An entry carries only the keys `scripts/lib/container_entry.py:ENTRY_MODELS` names, each
with its type. A key the model lacks fails the render with the key's name, so a new entry key
gets a line in that model in the same change.

The scaffolder appends the entry to `containers_list` in
`k8s/services.yml`, at the end
of the list but ahead of netpol-baseline. **The entry is born owned by Flux**, because Flux
applies every k8s entry, and no `owner` key marks it. netpol-baseline is ordered after every other entry, because it
is in `K8S_APPLIES_LAST`, and `test_derived_order_matches_todays_hand_ordered_list` holds the
list to the sorted order. Otherwise, where in the list doesn't matter: the renderer toposorts
on `build_k8s_dep_map` / `toposort_containers` (`scripts/renderer/template_filters/toposort.py`), and
three edges are derived automatically —

- a routed entry — one carrying a `hostname` — gets an edge onto `traefik`, as does a role
  whose own templates render a Traefik CRD without declaring a host,
- a gated entry, one with a `hostname` and no `auth_exempt`, gets one onto `authelia`, and
- each `K8S_APPLIES_LAST` role gets one onto the new entry.

If the new entry needs an ordering constraint no template carries — crowdsec before traefik,
sonarr and radarr before configarr, dri-device-plugin before jellyfin — declare it
with `depends_on: [<name>]` on the entry rather than moving it in the list.

A routed entry is gated unless it carries `auth_exempt: <reason>`, and a gated entry needs
`auth_tier: one_factor | two_factor` — the Authelia
policy for the service's LAN name, which the authelia role renders into its access_control
rules. A gated entry without a tier fails `validate/render_lib/k8s.py`
and the deploy. Pick `two_factor` for anything that acts on a stolen password alone (a shell,
a deploy trigger, a volume delete) and say why in the comment above the entry.

## 3. Secrets

Add it with the `add-secret` skill, never by opening `secrets/secrets.yml` with `sops`, and
reference it as `{{ variable_name }}` in a `secret.yaml.j2`. The `add-secret` skill covers the rotation
registry that has to be updated alongside.

To avoid **stale Secret keys**, read `.claude/rules/k8s-templates.md`, *Removing a key from a
Secret template*, before you remove a key from a `secret.yaml.j2`.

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
  probe half with a note, so re-run the gate once `observability` reads Ready.

The `deploy` skill has what each check before a merge catches.

**A role declaring `k8s_autodeploy: false` needs no step of its own.** renovate.json's rule is
held to the derived list by a test, so a new denied role adds its paths there, and the Renovate
lander derives its list from the checkout on each landing.

## 5. Verify the service, not just the pod

`probe.py health` proves the Deployment rolled out and nothing restarted in 180s. It cannot
see a broken UI behind a healthy pod, and an Authelia 302 fires in the middleware before the
backend is reached. Exercise the thing you added — the `homelab-ui` MCP server drives a real
browser against the LAN route, and `docs/claude/claude-tooling.md` covers it.
