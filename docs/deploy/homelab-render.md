# Rendering Manifests

`homelab-render` renders the k8s manifests from the git tree alone. Placeholder mode renders
each secret reference as Flux's `${<key>}`, and stub mode renders each as a stub. Host and
package modes render the host packages (*Render a host package*). The renderer writes only to
the directory it is given. `promote` and Flux carry a published bundle to the cluster.

*Renderer* in [the contracts](../archive/contracts.md) defines the interface.

## Render everything, or one role

```bash
uv run python scripts/renderer/homelab_render.py cluster --out /tmp/r2-render
uv run python scripts/renderer/homelab_render.py cluster --out /tmp/r2-sonarr --role sonarr
```

Both commands render in placeholder mode (*Placeholder mode*). `--secret-stubs FILE` alone
selects stub mode (*Modes* in [the contracts](../archive/contracts.md)). To render in stub mode,
write a stub file for the commit and pass it to `cluster`:

```bash
uv run python scripts/renderer/shadow_diff.py stubs --out /tmp/r1-stubs.yml
uv run python scripts/renderer/homelab_render.py cluster --out /tmp/r1-render \
    --secret-stubs /tmp/r1-stubs.yml
```

`--role TAG` renders only the tags it names, and it repeats. Without it, `cluster` renders
every k8s render target of daniel-box, the list
`scripts/renderer/renderer_lib/targets.py:render_targets` returns. A service renders when its
role has a builder, an entry whose `port` or `hostname` earns a default Service or route,
or a vendored manifest.

## The stub form

A stub render never reads a secret's value. Every secret renders as its stub instead, which the
filter `homelab_secret_stub` builds. A secret's name is its key in a template, and
`scripts/lib/secret_store.py:names` lists the names from the files under `secrets/values/`
(`secret-rotation.md`, *How a secret is stored*).

- A key `K` becomes `stub-` plus `K` with underscores turned to hyphens, such as
  `stub-email`. That shape is a valid DNS label, so a stubbed host name still passes
  `kubectl apply --dry-run=server`.
- `domain` takes no stub and no placeholder, because it is not a secret.
  The operator ruled on 2026-10-14 that it is a variable, not a secret, and deleted it from
  the store on 2026-10-15. Every render reads its value from
  `estate/vars.yml`.

One more filter serves the stale-stub-file refusal. `homelab_unstubbed_keys` returns the keys
whose value is not exactly its stub. It returns names only, never a value. The names it takes
come from `secret_store.names`, which reads names only, so the ciphertext files are enough. `homelab_render.py cluster --secret-stubs` refuses a stub
file that leaves any key without its stub, and writes nothing (*Write the stub file*).

## Render the cluster tree

Each tag becomes `DIR/cluster/<tag>/`. The directory holds the rendered manifests and a
`kustomization.yaml` whose `resources` list them in lexical order, the order
`kubectl apply -f <dir>/` reads a directory in. A tag that defers files also gets
`DIR/cluster/<tag>-deferred/`, with its own `kustomization.yaml`.

A role can vendor upstream files: manifests byte for byte under `files/upstream/`, and
Kustomize patches under `files/patches/`. The renderer copies both into `DIR/cluster/<tag>/`
under the same subdirectory names, after every pass that edits rendered text. The
`kustomization.yaml` lists the upstream files under `resources` and the patches under
`patches`. A placeholder render refuses a tag that vendors files and whose own render holds a
placeholder, because Flux would then substitute into the upstream bytes. No `$` in those bytes
is escaped. `tests/_k8s_render.py:rendered_docs` reads `render_tag`'s output, which
holds no vendored file, so the fleet guards never read them
(*Vendored upstream manifests*, below, says why that is accepted). The
one exception is the per-container resources guard in
`tests/k8s/workloads/test_namespace_resource_defaults.py`, which reads each vendored workload with its
patches applied.

### Vendored upstream manifests

The fleet guards do not read a vendored upstream file, and that is accepted. The `sha256` pin in
the role's defaults ties the bytes to upstream's release. The publish census names the objects
whose loss matters, and `probe.py health` resolves the vendored workloads
(`scripts/diagnostics/probe_lib/health_vendored.py`). To make upstream's objects meet every guard
would take a patch per object, and each refresh would have to merge those patches again.

A vendored file is never edited. A change to an upstream object is a Kustomize patch, and a field
a controller writes at runtime, such as `caBundle`, stays undeclared. A tag that
vendors files never substitutes, so a tag that needs a secret in its manifests is a tag of its
own.

A vendored Traefik plugin is source, not manifests. It sits under `files/plugins/<name>/`, the
renderer attaches nothing from there, and the role's builder ships it in a ConfigMap.
`scripts/dev/vendor_manifest.py` pins and refreshes both kinds.

### What a render with `--role` adds

A placeholder render with `--role` also writes the publish bundle, `DIR/flux/` and
`DIR/digests.json`, for the k8s tags it names, plus each shared kind's
`DIR/flux/<kind>.yaml` and `DIR/cluster/<kind>/`. `docs/deploy/flux-deploy-plane.md`'s *The bundle*
describes them. A stub render and a render without `--role` write none of them. A published tag whose role lists `render_sops_manifests`
also gets a byte copy of each `.sops.bin` file those entries name, a `secretGenerator` that
makes each Secret from them, and `decryption` on its Kustomization
(*Manifests placeholder mode leaves out*, below).

Every placeholder render also writes the image contexts (*Cluster output* in
[the contracts](../archive/contracts.md)).
`DIR/images/<name>/` holds one file per file of that image's build context, byte for byte
as `scripts/renderer/builders/image_context.py:context_data` returns it. `DIR/images/tags.json`
maps each name to its content tag, `sha-<12 hex>`, which
`scripts/renderer/renderer_lib/derived.py:content_tag` computes over those files. The renderer
writes the contexts of each role among the render's tags that lists `image_builder_builds`, and
of each role that one of those tags' roles names in `image_builder_uses`, because a consumer reads
only those images. A render
without `--role` therefore writes every one. A `--role` render writes the named builders'
contexts alone, and no `DIR/images/` when it names none. `--all-images` renders every
one whatever `--role` names, and the publish job passes it, because its `images` job builds
every context. Every placeholder render refuses an `--out` whose `images/` already holds a
file. A consumer's ref reads its tag
from the same computation. No
Kustomization's path reaches `DIR/images/`, and the bundle's footprints leave it out. A stub
render writes no image context, and `--shared-only` writes one only beside `--all-images`. `scripts/renderer/renderer_lib/images.py`
holds the writer and the checks. promote's `images` job builds and pushes the contexts.

`--image-digests FILE` pins each built image's ref at the digest `FILE` names, as
`<content tag>@sha256:<hex>`, and writes the map to `DIR/images/digests.json`. The publish job
passes the file its `images` job wrote. The render fails when `FILE` names no digest for an
image it builds, or when a ref carries none. Without the flag a ref carries its content tag
alone.

Every render, in either mode, stamps `checksum/restart` on the pod template of each workload
of a flux-owned tag that names a ConfigMap or Secret, less those its builder's `NO_RESTART`
names. Both modes hash the
placeholder-form documents and the digest of each secret's ciphertext
(`scripts/lib/secret_store.py:digests`), so they stamp the same value.
`docs/deploy/flux-deploy-plane.md`'s *Restart triggers* has the rule.

Every render, in either mode, also labels each PersistentVolumeClaim and Namespace of a
flux-owned tag `kustomize.toolkit.fluxcd.io/prune: disabled`, so Flux leaves the
object in place when it leaves the render (*Prune exemptions* in
[the contracts](../archive/contracts.md)). The label is
inserted as text and moves no other byte. `scripts/renderer/renderer_lib/prune_label.py` holds
the rule.

`cluster --out DIR --shared-only` writes the shared kinds, a root listing them and
`digests.json`, and renders no tag. The publish job calls it when no tag is flux-owned, with
`--all-images`, so the `images` job still finds every context and `tags.json`. It
takes neither `--role` nor `--secret-stubs`, and either beside it is a usage error. The
`cluster-vars` kind copies the dotenv file of each secret that a published tag names, byte for
byte, and lists every copy in its `secretGenerator`'s `envs`.

`cluster` exits 2 and writes nothing in six cases:

- In stub mode, the stub file does not stub every secret. The message names the secrets, never a
  value. Write a fresh stub file for the commit.
- A `--role` names a tag that is not a k8s render target of daniel-box.
- A directory it would write under `DIR/cluster/` already holds files from an earlier
  render, or `DIR/flux/`, `DIR/digests.json` or `DIR/images/` does.
- A render that writes the bundle cannot read the binary file of a secret that a published
  tag's role lists in `render_sops_manifests`.
- A tag to render is named `homelab`, the root Kustomization's name, after a member of
  `SHARED_KINDS`, or ends in `-deferred` (*Reserved names* in
  [the contracts](../archive/contracts.md)). An all-tag render refuses it
  too.
- The `dependsOn` edges a bundle render generates form a cycle
  (`docs/deploy/flux-deploy-plane.md`, *Ordering: `dependsOn`*).

It exits 1 when a template fails to render, and it writes nothing then either. It also exits
1 when a flux-owned tag's restart target names no rendered workload or reads a secret that has no
file. A placeholder render exits 1 in three more cases: an
image context holds a secret's sentinel, a rendered ref names a built image with a tag other
than `DIR/images/tags.json`'s, or a Kustomization path reaches `DIR/images/`. It exits 64
on a usage error. `scripts/lib/exit_codes.py` holds the four codes as its `RENDER_*` family.

### The render context

A role's templates render with these variables:

- role defaults, `estate/vars.yml` and `k8s/vars.yml`, in that rising precedence, with the stub file's
  variables over both. No host's host_vars merge in: a template or a builder names the host it
  reads, as jellyfin's builder reads the `render_gid` of `hosts[k8s_primary_node]`;
- `services`: every entry of `k8s/services.yml`, in the dependency order of
  `toposort_containers`. `scripts/renderer/renderer_lib/context.py` sorts it with
  `scripts/renderer/template_filters/toposort.py`, and templates read that order. An entry's position
  in the list therefore does not matter: an ordering no template carries goes in
  `depends_on:` on the entry;
- `container_item`, the tag's own entry from that list;
- `hosts`, one entry per `hosts/<host>/vars.yml`, holding that host's literal value of each key
  in `scripts/lib/render_context.py:_HOSTS_KEYS`. `k8s_pi_client_ip` in `k8s/vars.yml` reads
  `hosts['daniel-pi0'].server_ip`, so it is daniel-pi0's address, not daniel-box's.

The render is strict. A name that no layer supplies stops the render with an error naming it.
The render guards under `scripts/validate/` print `STUB` instead, and lay stub values such as
`server_ip` under every layer. The renderer does neither. An undefined attribute
still takes its `| default(...)`.

The same rule holds one level down. A variable whose value names an undefined variable, such
as `x: "{{ no_such_name }}"`, is left undefined rather than resolved to `STUB` or `None`, so a
template that reads `x` stops the render. One that nothing reads costs nothing. Every
inventory value resolves under the strict context, and host mode relies on the rule: it
withholds the secret keys, so a value that reads one is dropped. A `hosts` entry carries only
a host's literal values, so none of them can fail to resolve.

### The file rules

A role's builder writes its manifest files (*A role's builder*). The renderer adds the files
below to what the builder returns, and checks the builder's list against the role's entry.

- **The file list.** `scripts/lib/k8s_roles.py:resolved_manifest_files` names the files the
  builder must write: `service.yaml` for an entry with a `port` and `ingressroute.yaml` for
  one with a `hostname`, less those the builder's `OMITTED_DEFAULTS` lists. Such
  a route leaves no string in the role, so
  `scripts/renderer/template_filters/toposort.py` derives the traefik edge from the entry's
  `hostname`. An entry's `public_route: false` makes the default route LAN-only: it renders
  the `.local.` name and no public one, whatever `k8s_public_route` says.
- **The claims.** Each `k8s_claims` entry renders to `claim-<name>.yaml` through
  `scripts/renderer/builders/role.py:claim`.
- **The declared Secrets.** Each `render_secrets` entry renders to `secret-<name>.yaml`
  through `scripts/renderer/builders/role.py:declared_secret`. An entry is `{name,
  string_data}` with an optional `namespace`, and `string_data` maps each Secret field to the
  SOPS key its value comes from. `scripts/renderer/renderer_lib/cluster.py:secret_entries`
  refuses any other shape, a value that is no SOPS key, and a file name the role's builder
  already writes. A Secret with a literal field, a conditional field or a payload is written
  by the role's builder.
- **The prune label.** Every document of a role's files, its claims and its declared Secrets
  is stamped `homelab/role: <tag>` by `scripts/renderer/builders/role.py:texts`. authelia and
  nut opt out with `PRUNE_LABEL = False` in their builders.
- **The deferred files.** The renderer writes what the builder's `deferred(ctx)` returns,
  unlabelled, into `DIR/cluster/<tag>-deferred/`.

### A role's builder

[Python Builds the Cluster Manifests](../adr/0046-python-builders-render-the-cluster-manifests.md)
rules that a Python builder, `k8s/roles/<role>/builder.py`, renders each role's manifests, and
that Jinja keeps the text payloads. A role with no builder renders nothing.
`k8s/roles/bento-pdf/builder.py` is a whole example:

```python
def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "networkpolicy.yaml": [edge.egress(ctx, "bento-pdf", internet=False)],
        "service.yaml": [edge.default_service(ctx)],
    }
```

- **The contract.** `manifests(ctx)` returns each manifest file's documents, keyed by file name.
  `ctx` is the render context (*The render context*). The file list is what it returns, and it
  holds a `service.yaml` or `ingressroute.yaml` whenever the entry earns one.
- **Other entry points.** `deferred(ctx)` writes the `<tag>-deferred` files. `verify(ctx)` and
  `precheck(ctx)` write the files of the role's `<tag>-verify` and `<tag>-precheck` Jobs, and
  read the builder's own documents as `manifests_documents`.
- **The constants.** `OMITTED_DEFAULTS`, `PRUNE_LABEL`, `ROLLOUT_TIMEOUT`, `NO_RESTART` and
  `OUTSIDE_SECRETS` are literals at the top of `builder.py`, because readers take them from the
  file's syntax (`scripts/lib/repo_paths.py:BUILDER_CONSTANTS`).
- **The parts.** A builder too long for one module splits into `builder_lib/`. The entry points
  and constants stay in `builder.py`.
- **The claims and declared Secrets.** `k8s_claims` and `render_secrets` stay role defaults.
- **The text.** A builder's manifests carry no `#` comment, so a reason goes in the builder
  source beside the field.

**Start from the shared shapes.** Write no second copy of one:

| Module under `scripts/renderer/` | What it holds |
|---|---|
| `builders/workload.py` | the workload shell, the hardened container security context, container resources, the node preference, the required node pin and the linuxserver.io env |
| `builders/edge.py` | a Service and the default Service (`service` takes a `namespace`), the IngressRoutes of an entry (`default_ingressroutes`) and of any other Service (`ingressroutes`), `route_tls`, the Service and EndpointSlice of a `host_backed` entry, the monitoring route (a second one takes a `door` suffix) and the caller fence |
| `builders/route_copies.py` | the Middleware, TLSOption and origin-pull CA copies that a namespace with its own routes needs |
| `builders/crowdsec.py` | the CrowdSec agent's init containers, sidecar and volumes |
| `builders/wireguard.py` | the Mullvad WireGuard sidecar, with its netns-reset ConfigMap, volumes and sysctl |
| `builders/servarr.py` | the \*arr Deployment, its exportarr sidecar and the Allowed Hosts env |
| `builders/postgres.py` | a single-writer Postgres and the fence on its port |
| `builders/rbac.py` | a ServiceAccount, and a Role or ClusterRole with its binding |
| `builders/cron.py` | a CronJob (`cron_job`), and the pod of one that runs a Python script (`script_pod`) |
| `renderer_lib/digest_job.py` | the digest-named Job and its script ConfigMap, and `roll_digest8`, which names a check Job after everything that rolls its workload |
| `renderer_lib/digest8.py` | the digest a Job's spec carries |

A route with no forward-auth names `session-strip`, a route written whole included.
`tests/repo/_builder_shape_rows.py` fails a literal `securityContext`, `resources` or `PUID`/`PGID`
entry, and a Deployment or DaemonSet that writes a field `spec_shell` or `pod_shell` owns. It also
fails a literal Role, ClusterRole, binding or CronJob outside the files its rows allow. A root
container's `securityContext` stays literal.

**Secrets.** A builder never holds a secret's value: it holds a `SecretRef`, whose one legal use
is a bare f-string field. The render builds each role twice with two different tokens and refuses
a result that depends on a secret's value, so each secret ships whole or not at all
([Python Builds the Cluster Manifests](../adr/0046-python-builders-render-the-cluster-manifests.md)
says what that check accepts).

**Payloads and other files** (`scripts/renderer/builders/payload.py`):

- `payload` renders a config file or a script under `templates/config/`, where each secret is a
  token.
- `public_payload` renders a file that the builder parses or hashes, and fails on a secret key.
- `role_file` reads a file that must not be rendered, and `role_file_base64` a binary one. A read
  of a sibling role's file is written in `builder.py` with a literal path and `role=`, so that
  `scripts/lib/k8s_lookups.py:cross_role_files` finds the edge.
- `repo_file` reads a file another tree owns.
- A `render_sops_manifests` entry of a builder role names a file the builder writes.

### Where render metadata lives

A role's builder holds what the render needs to know about the role, as its entry points and
constants (*A role's builder*). `image_builder_builds` in `defaults/main.yml` lists the images
the role builds. `image_builder_sites` reads that file only, and raises on a role without it.
`image_builder_uses` lists the other roles whose images the role's pods run.

The render reads no role's `tasks/`, and no role under `k8s/roles/` has one.

The renderer holds one default as a constant, `scripts/lib/k8s_roles.py:ROLLOUT_TIMEOUT_DEFAULT`.

**The test harness reads this render.** `tests/_k8s_render.py:rendered_docs` and
`rendered_texts` read `render_tag`'s files and deferred files in stub mode, so a fleet guard
reads the labelled bytes. They stop before the restart stamp and placeholder mode.
`render_role_template` renders one payload template, or one file a builder writes, unlabelled
with `role_context`'s variables, for a guard that sets a value the inventory does not hold. A
name such as `configmap.yaml` returns that file from the builder, and a name such as
`config/config.alloy.j2` renders the payload. `scripts/validate/render_lib/k8s.py` validates
the same stub-mode files, and the files each tag's `verify` and `precheck` write too.

### How the renderer writes a document it builds

The renderer builds some documents itself: the Flux Kustomizations and the snapshot, soak,
pre-pull and gate Jobs. It writes each one through
`scripts/renderer/renderer_lib/manifest_yaml.py:dump` or `dump_all`, never through
`yaml.safe_dump`. A role builder's documents go through `dump_manifests` in the same module
(*A role's builder*).

PyYAML writes YAML 1.1, and Flux and kubectl resolve a plain scalar by go-yaml's rules. PyYAML
takes `05094468` for a string and writes it without quotes, and go-yaml reads the integer
5094468. On 2026-11-27 a role's `digest8` had that value, its snapshot Job failed Flux's dry
run on the env value's type, and the promotion set `DEPLOY_HOLD`. About 1.6% of 8-hex digests
have such a shape. `dump` quotes every string `manifest_yaml.py:GO_YAML_NON_STRING` matches.

The `renderer-lib-writes-yaml-through-manifest-yaml` row of
`tests/repo/census_rows/test_census_rows_text.py` refuses a direct PyYAML write in
`renderer_lib` and in `scripts/renderer/builders/`. `scripts/renderer/tests/manifests/test_manifest_yaml_properties.py` checks the
writer against the YAML 1.2 core schema's own resolution rules with generated strings.

## The Jinja dialect the renderer accepts

[A Limited Jinja for Templates](../adr/0028-the-renderer-supports-a-closed-jinja-subset.md) specifies the Jinja subset
the cluster render accepts: every filter and test, and the variable semantics.
`scripts/renderer/renderer_lib/dialect.py` holds the two literal sets. `renderer_env` holds
only those filters and tests and defines no `lookup`, so a template off the list fails the
render with an error naming the construct. To add a construct, add it to the literal, the ADR's
table and a case in `scripts/renderer/tests/_dialect_cases.py`, in one PR.

`scripts/renderer/tests/manifests/test_renderer_dialect.py` compares each construct with its literal, and
holds every template, variable value and render-key value of the k8s roles to the list. Host and package modes
render through `strict_env`, which the subset does not bind.

A template or a role default names a file from its role, never from the tree's root.
`role_file('files/x.py')` is the path of a file in the role being rendered, and
`role_file('files/x.yaml', role='crowdsec')` is one in a sibling role.
`repo_file('hosts/lib/host_lib.py')` is a path from the repository root, for a file no role
holds. `scripts/lib/role_files.py` defines both, and `make_env` registers them in every
environment. Each resolves from `role_path`, the rendering role's directory, which
`render_context` sets. A test that renders a copy of a role therefore reads the copy, and a
copy whose templates call `repo_file()` or name a sibling role is laid out as
`<root>/k8s/roles/<tag>`. `scripts/lib/k8s_lookups.py:cross_role_files` reads the
`role=` form to find which roles read another role's files.

A template census in `scripts/renderer/tests/` parses every template of the k8s roles and
`k8s/templates/`. It fails when a filter or test name does not resolve in the environment
the renderer renders with.

### Derived values

One value a builder or a template reads is stated by no file. `k8s_built_image_tags`, which
`scripts/renderer/renderer_lib/cluster.py:role_context` adds, maps each built image to
its content tag:

- `scripts/renderer/renderer_lib/derived.py:content_tag` computes the tag: `sha-` and the first
  12 hex digits of `sha256` over the build context's files, each name mapped
  to its text, sorted case-insensitively and encoded by `json.dumps`.
- `scripts/renderer/builders/image_context.py:context_data` returns those files. The
  entry's `image_builder_dockerfile` renders to `Dockerfile`, each `image_builder_context`
  source renders as a template, and each `image_builder_context_files` source is read as it
  is. Such a source may be a folder, whose files land under the folder's name in the context.
  Every text ends in one newline, after its trailing whitespace is cut. Two sources that write
  the same file stop the render, and so does a hidden name in the context.
  `scripts/deploy_tools/ci_images.py:content_tag` holds a second copy, because the job that holds
  `packages: write` imports no renderer code.
- Each `image_builder_builds` entry's variables are image-builder's defaults under the calling
  role's context, with the entry's vars over both. `role_path` stays the calling role's, so a
  build's `role_file()` paths name that role's files. The variables hold no secret key
  (`scripts/renderer/renderer_lib/task_inputs.py:site_variables`), because the parent renders
  the entry's vars, its `when:` conditions, its Dockerfile and its context templates, and no
  child process stands between them and a secret. A template or a value that names one fails
  with an undefined name, as `payload.public_payload` does.
- An entry whose `when:` is false adds no tag, as valheim's does without mods. Every role reads
  the map as `{}` when it builds nothing.

`scripts/renderer/builders/workload.py:built_image` returns the ref of an image the role builds or uses,
from the map. No role default reads the map, because the context resolves in one pass before
the map exists (`scripts/renderer/renderer_lib/cluster.py:role_context`).

`scripts/deploy_tools/tests/release/test_ci_images.py` holds one tag as the literal ansible-core
2.22 computed from the same files.

## Placeholder mode

Placeholder mode is the mode the publish job runs (*Only placeholder mode publishes* in
[the contracts](../archive/contracts.md)).
`cluster` without `--secret-stubs` renders every secret reference as `${<key>}`, where `<key>`
is the secret's name. Flux substitutes the real values at apply time.

`scripts/renderer/renderer_lib/placeholders.py` renders in three passes, because the escape
would also escape a placeholder emitted before it:

1. The context maps each secret key `K` to the sentinel `HOMELAB_SECRET__K__END`. Letters and
   underscores survive `default`, `indent`, `to_json` and `~` intact, and a sentinel is a
   valid YAML plain scalar, so a render the renderer parses itself still parses.
2. In a directory that substitutes, every `$` followed by `$`, by `{` or by a sentinel becomes
   `$$`. Flux reads `$$` as one literal `$`, so every run of dollars survives substitution as
   written. A literal `${HOME}` renders as `$${HOME}`, and a bare `$$` as `$$$`.
3. In a directory that substitutes, every sentinel becomes `${K}`.

The renderer pins no live fact, because no value a template reads comes from live state. Every
value outside the secret keys is therefore the same on both sides of a round trip. A value a
template needs from the cluster moves into the repo, as a stored secret, a file or a computed
value.

### Which directories substitute

The unit is the Kustomization directory under `cluster/`, so `<tag>` and `<tag>-deferred`
are decided apart. A directory's key set is the keys whose sentinel its render holds.

- **A directory substitutes when its key set is not empty.** Passes 2 and 3 run on it, and
  its Flux Kustomization carries `postBuild`.
- **A directory with an empty key set** is written exactly as rendered, every `$` included.
  Flux applies it with no `postBuild`, so it never reads that `$` as syntax, and an escape
  there would reach the cluster as a literal `$${`.

- **A document that opts out keeps its text, even in a directory that substitutes.**
  Flux's Kustomize controller skips substitution on a resource whose label or annotation
  `kustomize.toolkit.fluxcd.io/substitute` is `disabled`, so passes 2 and 3 skip it, and
  rules 1 to 4 read none of its references. The Flux CRDs in the `flux` tag carry it, and
  the Kustomization CRD's description holds a literal `${`. Escaped, that `${` came back
  from the pinned CLI as `$${`. A sentinel left in such a document fails rule 2.

The key set is the one source for every reader that asks whether a directory substitutes,
and each reads it in process from `PlaceholderRender.key_sets`: the escape, the round trip,
the five secret rules, and the `postBuild` writer. pihole substitutes, because its
Secret holds keys, and `pihole-deferred` does not.

### Every tag renders in placeholder mode

Placeholder mode renders every tag it is asked for, as stub mode does. It skips no tag, so a tag
that cannot render with sentinels fails the render instead of being left out. A builder that
parses a JSON key fails this way, because a sentinel is not JSON.

A `<tag>-deferred` directory is a different thing: it holds the files a role's builder
writes from `deferred(ctx)`.

### The five secret rules

`scripts/renderer/renderer_lib/secret_checks.py` runs five rules after every placeholder
render, before anything is written. The rules are enforced with no exemption list: any
violation makes `cluster` exit 1. Each line names the
rule, the tag, the file, the document as `Kind/name` or the refused form, and the key.

| Rule | Reads | Refuses |
|---|---|---|
| `known-key` | the output of a directory that substitutes | a `${NAME}` whose name is no secret's |
| `no-bare-dollar-brace` | the output, read as Flux reads it, each `$$` paired first | a `${` that is not a placeholder of pass 3, and a sentinel fragment in any directory |
| `confined-to-secret` | the kind of each rendered document | a placeholder outside `kind: Secret`, except `email` (`PLACEHOLDER_ANYWHERE`) and `r2_bucket` in a `BackupTarget` (`PLACEHOLDER_KIND_EXEMPT`) |
| `no-whole-file-key` | the output | a placeholder of a secret with a `.sops.bin` file, whose value Flux cannot substitute as written |
| `no-secret-in-vars` | every Jinja string in a role's `defaults/main.yml` and in the vars files | a secret key, bare or through a `vars` lookup |

Rule 5 refuses a role default or an inventory value whose Jinja names a secret key: bare, through a
literal `lookup('vars', 'K')`, or through a `lookup('vars', X)` whose argument is not a
literal, because nothing shows which variable it reads. It reads
`k8s/roles/*/defaults/main.yml`, `estate/vars.yml`, `k8s/vars.yml`, `hosts/vars.yml` and
`hosts/<host>/vars.yml`
(`scripts/renderer/renderer_lib/var_aliases.py:vars_file_refusals`). The runtime check of
`isolation.run_builder` needs it. The parent evaluates a role's defaults with the mode's
secret values, so a default that named a key would hand a builder the value under a name
that is no secret, and the builder's two builds would not differ.

No rule reads a template's syntax tree. The operator ruled on 2026-12-17 that the
scan of the templates is deleted and the payload templates that name a secret stay as
they are. A payload template renders through `payload()` in its builder's child, so one that
transforms a secret, as `{{ K | upper }}` does, makes the two builds differ and the role is
refused. A transform that leaves a token unchanged, such as `trim` or `indent` on a
single-line key, ships the secret whole and without the transform. Two more things ship
unchecked, as [Python Builds the Cluster Manifests](../adr/0046-python-builders-render-the-cluster-manifests.md) accepts: a secret replaced by a constant, as `{% if K == 'x' %}`
does, and a branch no render reaches.

A build's Dockerfile and context templates render in the parent, so no token stands in for a
secret there. `task_inputs.site_variables` leaves every secret key out of their variables,
and a template that names one fails to render.

`secret.py set` refuses a hash that holds a colon.

Rules 1 to 3 must find their named members, so a rule that stops matching cannot pass: rule 3
`${email}` in traefik's `traefik-static` ConfigMap, rule 1 a placeholder in authelia's config
Secret, and rule 2 the escaped `$${` in qbittorrent's `qbittorrent-netns-reset` ConfigMap. Rule 4
takes its names from the files, so it has no list to hold. A `--role` render asserts a member only
for the tags it rendered. Rule 5 reads the whole tree of defaults and vars files on every run.

`scripts/renderer/tests/secrets/test_renderer_secret_checks.py` holds each rule's flagged
cases, and `test_renderer_secret_checks_tree.py` the clean fleet render and the named members.

### Manifests placeholder mode leaves out

A multi-line key cannot pass through a placeholder, because Flux deletes every newline from a
substituted value. An all-digit key that stands alone in its field cannot either, because Flux
drops the template's quotes and types the value as a number. Each such key goes into a small
Secret of its own. The role lists that Secret's manifest in the defaults variable
`render_sops_manifests`, and placeholder mode emits no document for it. It drops the file
before pass 2 and rebuilds the directory's `kustomization.yaml` without it, so its key counts
in no key set and in no standalone set. Stub mode still renders it.

| Role | Entry | Secret | Key |
|---|---|---|---|
| `qbittorrent` | `mullvad-account-secret.yaml` | `qbittorrent-mullvad-account` | `mullvad_account` |
| `authelia` | `oidc-jwk-secret.yaml` | `authelia-oidc-jwk` | `authelia_oidc_rsa_key_content` |
| `flux` | `github-status-secret.yaml` | `flux-github-status` | `flux_github_app_id`, `flux_github_app_installation_id`, `flux_github_app_private_key` |
| `vault-mcp` | `passphrase-secret.yaml` | `vault-mcp-passphrase` | `livesync_e2ee_passphrase` |

A wrong entry would hide a whole Secret from the publish and from the round trip, so the
`sops-manifest-entries` check in `renderer_lib/sops_entries.py` holds the lists on every
placeholder render. `cluster` exits 1 and writes nothing when an entry:

- names a file the role does not render;
- renders anything but exactly one document, of kind `Secret`;
- has a field whose value is anything but one whole secret;
- has a field whose name ends like a file that SOPS reads in another format, such as `.json`;
- names a secret that has no `.sops.bin` file.

The check reads the keys from the entry's sentinel render, so a key reached through an alias
counts. A `--role` render checks only the tags it rendered.

In a published tag, `scripts/renderer/renderer_lib/sops_entries.py:attach_secret_files` puts two
things in the entry's place: a byte copy of each secret's `.sops.bin` file, and a
`secretGenerator` entry in `kustomization.yaml` that makes the Secret from the copies.
`docs/deploy/flux-deploy-plane.md`, *Secrets that ship whole*, says what Flux does with them.

No check reads a template for the name of such a secret. Every role writes its
`render_sops_manifests` entries through its builder, and a payload template renders through
that builder, so a template that names one ships the key's placeholder. Rule 4 refuses that
placeholder in any render that reaches the template, and rule 3 refuses it outside a Secret.
A branch no render reaches goes unchecked, one of the losses [Python Builds the Cluster Manifests](../adr/0046-python-builders-render-the-cluster-manifests.md) accepts, and a `--role`
render checks only the tags it rendered, which CI's full render covers.

## The round trip

`shadow_diff.py roundtrip` proves that Flux's substitution of the placeholder render gives the
stub render back, object for object (`scripts/renderer/renderer_lib/roundtrip.py`). It needs the
pinned flux CLI on `PATH`. CI's `flux_roundtrip` job runs it, and it also runs on daniel-box.

```bash
uv run python scripts/renderer/shadow_diff.py roundtrip --out /tmp/r2-roundtrip \
  --role configarr --role karakeep --role home-assistant
```

### What the pinned flux CLI does

`shadow_diff.py fluxprobe` builds fixture directories with the pinned CLI and fails unless each
expected output appears. `scripts/renderer/renderer_lib/flux_probe.py` holds the fixtures. One
measured behaviour shapes the rules below: **no way of writing a template keeps a lone value as
text**. Flux substitutes into a resource it has already serialised, so `"${n}"` comes back as an
integer or a boolean when the value reads as one.

## The standalone-value guard

A *standalone use* is a placeholder that is the whole scalar of a field, such as
`email: ${email}` or `account: "${mullvad_account}"`. Flux substitutes without the template's
quotes, so it types a standalone value by its text (*What the pinned flux CLI does*). A value
such as `0123`, `yes`, `1e3`, `null` or `2001-12-14` stops being the same string. In a
Secret's `stringData` the apply then fails, and elsewhere the object changes meaning. No
template shape fixes it, so the guard checks each value when `secret.py set` stores it.

- **The renderer names each key's standalone uses.** After pass 3, `placeholders.py` parses
  every document of a directory that substitutes. A key joins the directory's standalone key
  set when its `${K}` is the entire parsed value of a scalar, in any quote or block style.
  `x-${K}`, or a placeholder inside a block that holds more text, is not standalone.
- **`secret.py set` checks the value.** It reads the standalone key sets from a placeholder
  render, and refuses a value the resolver refuses when its key is in one. It prints the key
  and never the value.
- **The round trip reads the same sets.** In its second pass a key that stands alone under
  any rendered tag keeps its plain stub (*The round trip*). No committed list of those keys
  exists.
- **The resolver** is `scripts/lib/plain_scalar.py:refused`. It refuses a value when either of
  two readers takes its bare text for anything but the same string. The first is PyYAML's
  `safe_load`, a YAML 1.1 reader, which types timestamps and sexagesimal numbers, and which
  changes or rejects any text that is no valid plain scalar. The second is a port of the
  plain-scalar resolver of go-yaml v2.4.4, the version the pinned CLI carries. It types
  `1e3`, `08`, `0o17` and `y`, which PyYAML reads as strings. The flux probe holds both to
  the pinned CLI. The resolver also refuses a value holding a tab, a line break (NEL, U+2028
  and U+2029 included) or one of `,[]{}?`, and a value with a leading `:`. Each reads back as
  the same string alone but breaks once Flux puts it in a field or a flow collection. Quoting
  the placeholder in the template does not help, because Flux serialises the resource again
  before it substitutes (the next section). To fix a refused value, rotate it to one that
  holds none of those characters, or give the key a Secret that the role lists in
  `render_sops_manifests`, as `mullvad_account` has: its value is all digits.
- **The guard is enforced with no exemption list.** Every key with a standalone use is in
  a standalone key set.

A value inside longer text has no standalone use, and `secret.py set` judges it where the render
places it (`scripts/secrets_mgmt/value_rules.py:placement_problems`):

- **Flux's `kustomize-controller` serialises each resource again before it substitutes.** The
  resource goes through JSON and go-yaml v2, which picks each string's scalar style itself
  and folds a long scalar at 80 columns. The template's quotes are gone by then: a template's
  `'requirepass ${K}'` reaches substitution as the plain scalar `requirepass ${K}`. Quoting
  the placeholder therefore protects nothing, and only a multi-line string, which go-yaml
  writes as a `|` block, keeps a ` #` or `: ` in the value as text.
- **The check substitutes the value into that serialisation, parses it, and compares.**
  `scripts/renderer/renderer_lib/flux_substitution.py:breakages` substitutes the one key into
  `manifest_yaml.dump_as_flux`'s text, and leaves every other reference as a placeholder, so a
  sound rotation is not blocked by another key's value. The result must parse to the
  placeholder resource with that reference replaced in its strings. A ` #` that cuts the value
  short, a `: ` that fails the build, a `'` in a single-quoted scalar and trailing
  spaces where a scalar folds all differ, with no list of characters. On every placement in
  nine roles' renders, it broke exactly the values the pinned `flux build` broke.
  `fluxprobe` holds it to the pin: it builds a plain, a single-quoted, a folded and a block
  field with a breaking and a sound value each, and fails when `breakages` disagrees with
  the CLI on any of them.
- **It cannot see what two values form together.** `secret.py set` decrypts nothing, so it holds
  one value. When two keys share a field, a ` #` or `: ` that forms where they meet passes the
  check. Each refusal names the key, the field and the resource, never the value.
- **It judges Flux's layer only.** A value Flux publishes whole can still break a config
  file held in a string, such as a `'` inside authelia's single-quoted `hmac_secret`. The
  app parses that layer, and the check does not read it.
- **A URL is the one app layer the check reads.**
  `scripts/secrets_mgmt/value_rules.py:url_problems` refuses a value that holds `@`, `:`, `/`,
  `?`, `#` or `%` where the render places its key inside a URL, because the app would read the
  character as the URL's own syntax. A reference sits inside a URL when a `scheme://` precedes
  it in the same run of text, up to whitespace or a quote. The operator ruled on 2026-12-17 to
  refuse these six characters rather than percent-encode them. A key referenced after the URL's
  `?` sits in its query string, where `&`, `=` and `+` are refused too; in a path or a host they
  pass. Every one of these characters passes for a key placed outside a URL.

When `secret.py set` refuses a value, it writes nothing, so the secret's file and the live objects
keep the old value. The operator ruled on 2026-10-13 what follows: rotate the value to one that
stays a string (**operator-only**), or list the Secret that holds it in `render_sops_manifests`,
which ships the value whole.

## Write the stub file

The file is a function of the git tree alone, so an agent, CI and the operator write the
same bytes for one commit. It reads only the secrets' names, from their files' names, and
decrypts nothing.

```bash
uv run python scripts/renderer/shadow_diff.py stubs --out /tmp/r1-stubs.yml
```

The file holds every stub and the sentinel `homelab_secret_stubs: true`. Pass it only to the
renderer, never to a run that applies anything.

A stub file goes stale when a secret key is added or removed, so write a fresh one for each
commit you render.

## Hash a render tree

`shadow_diff.py digest DIR` prints one line per directory under `DIR/cluster/`, as
`<directory> sha256:<hex>`, then a `total` line over every file under `DIR`. Each hash covers
every file's path relative to its directory and the file's bytes, with paths sorted by byte, so
no line depends on the absolute directory or the locale. A render of some tags gives the same
lines for those tags as a render of all of them. `digest_line` and `directory_digests` in
`scripts/renderer/renderer_lib/shadow.py` build the same lines for the determinism tests.

It exits 64 on a usage error. `scripts/lib/exit_codes.py` holds the codes as its `SHADOW_*`
family.

## The advisory render-diff job

`.github/workflows/render-diff.yml` renders the merge base and the PR head with one
`--revision`, prints the head's digest, and prints the difference of the two trees with
`shadow_diff.py diff`. That subcommand pairs the two trees' files by path and hands each YAML
or JSON pair to `dyff`, which compares by structure. A reordered key therefore prints nothing,
and a changed field prints its path. Every other file gets a text diff, and a file in one tree
alone is named. The subcommand skips `digests.json`, because its hashes cover raw bytes and
move on a reorder; the digest step prints those bytes' hashes. When `dyff` fails on a pair, the
subcommand prints the rest and exits 2. The job starts only for a change under
`scripts/renderer/` or `scripts/lib/`, or to `uv.lock` or `pyproject.toml`, so a change to a
role or to host vars prints no diff. The job fetches `dyff` through
`.github/actions/pinned-tool`, pinned by version and sha256. The job sets
`continue-on-error: true` and no ruleset requires it, so it blocks nothing. A reviewer reads
the printed diff before merging a change to the renderer or to a package it imports.
`renovate.json` disables automerge for the dependencies of the renderer (`jinja2`, `pyyaml`,
`markupsafe`, and `pydantic` with its four), so a bump of one waits for that read.
`scripts/tests/test_renovate_renderer_closure_no_automerge.py` holds the rule to the imports
of the renderer and to `uv.lock`. The operator ruled on 2026-11-07 that the job stays
advisory and that these bumps never automerge.

## The render is deterministic and reads only the repo

Four test modules, `scripts/renderer/tests/bundle/test_renderer_determinism_0.py` to
`test_renderer_determinism_3.py`, render every tag twice under different hash seeds and require
identical trees. Each render runs in a subprocess whose audit hook ends it on a file opened
outside the repo and the interpreter, on a socket connect and on a program start
(`scripts/renderer/tests/_render_audit_child.py`). The same subprocess blocks `import ansible`.
CI uploads each directory's digest line as a `render-digests-shard<n>` artifact, to compare with
`shadow_diff.py digest` of a local render.

## What the render does not cover

A cluster render covers each role's applied directory, its deferred directory and its claim
files, and the shared kinds such as `homelab-namespace`. Files on a host are outside it, and
they belong to the host plane (*Render a host package*).

## Render a host package

Host mode renders one host's package from `hosts/<host>/package.yml`, and package mode one
shared package from `hosts/packages/<pkg>/package.yml`:

```bash
uv run python scripts/renderer/homelab_render.py host --host daniel-pi0 --out /tmp/h3
uv run python scripts/renderer/homelab_render.py package --name homelab-updater --out /tmp/h3
```

`scripts/renderer/renderer_lib/host.py` has the spec and component grammar, `host_manifest.py`
the manifest that `homelab-reconcile` reads, `host_arms.py` what each arm declares, and
`host_outputs.py` the secret-bearing files. Every package is `arch: all`, except
`homelab-tools`, which renders one tree per architecture, each with its own `nfpm.yaml`.

### Shared names for the host slices

Every host package uses these names:

- A script installs in `/usr/lib/homelab/`.
- A unit installs in `/usr/lib/systemd/system/` and is named `homelab-*`, because reconcile and
  `prerm` act on that prefix alone. A drop-in on another package's unit is
  `/usr/lib/systemd/system/<unit>.d/50-homelab.conf`.
- An enable link is a symlink to `../<unit>` under `<target>.wants/`. systemd adds a `Wants=` for a
  symlink only. Each host package ships its own links, so a host arms a shared timer by shipping
  its link.
- A unit that reads a secret declares `Wants=` and `After=homelab-secrets.service`, never
  `Requires=`. It loads a credential with `LoadCredential=<name>:/run/credstore/<key>`.
- A writer of textfile metrics never creates `/var/lib/node-exporter-textfile`.

### Host mode renders no secret

Host mode has no substitution step after it, so it renders no placeholder and escapes no `$`.
A template that reads a secret, or a value aliasing one, fails the render
(`scripts/renderer/tests/host/test_renderer_host_mode.py`). A `${` in a host template is shell,
and renders byte for byte. The files in *Secret-bearing files* are the exception.

### Secret-bearing files

A host file that holds a secret reference is a declared output, listed under a spec's
`outputs:`. The renderer writes each reference as `${<key>}`, the file installs under
`/usr/lib/homelab/secret-templates/`, and `homelab-secrets` renders it on the host
(`scripts/renderer/renderer_lib/host_outputs.py`).
