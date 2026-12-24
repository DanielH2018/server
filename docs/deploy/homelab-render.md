# The homelab-render renderer

`homelab-render` renders the k8s manifests from the git tree alone. Placeholder mode renders
each secret reference as Flux's `${<key>}`, and stub mode renders each as a stub. Host and
package modes render the host packages (*Render a host package*). The renderer writes only to
the directory it is given. `promote` and Flux carry a published bundle to the cluster.

C1 in [the contracts](../archive/contracts.md) defines the interface.

## What is in place

- `scripts/renderer/template_filters/secret_stubs.py` holds the stub form. It is the one
  definition that `homelab_render.py` and `shadow_diff.py` share, so neither restates it.
- `scripts/renderer/shadow_diff.py stubs` writes the stub file a stub-mode render takes.
- The renderer pins no live fact, because no value a template reads comes from live state
  (*The renderer pins nothing*).
- `scripts/renderer/homelab_render.py cluster` renders into the C1 layout. It applies the file
  rules (*The file rules*), and renders every k8s render target of daniel-box.
- `scripts/renderer/renderer_lib/context.py` builds the variables a role's templates see,
  and `renderer_lib/cluster.py` renders each tag and writes its directories.
- `scripts/lib/container_entry.py:parse_containers_list` parses `k8s/services.yml`'s
  entries once, before any template reads `services`. It refuses a malformed entry, so a
  template filter never sees one.
- `scripts/renderer/builders/` holds the builder path of
  [ADR-0046](../adr/0046-python-builders-render-the-cluster-manifests.md): a role with a
  `builder.py` renders its manifests through it (*A role's builder*).
- `scripts/renderer/renderer_lib/derived.py:content_tag` computes each built image's tag
  (*Derived values*), and `scripts/renderer/renderer_lib/targets.py:render_targets` lists the
  tags a host renders.
- `scripts/renderer/renderer_lib/jinja_filters.py` holds the Ansible-dialect filters, so the renderer
  imports no ansible-core. `scripts/renderer/tests/manifests/test_renderer_filters.py` holds each to the
  value ansible-core 2.22 returned for the same call.
- `scripts/renderer/shadow_diff.py digest` hashes a render (*Hash a render tree*).
  `scripts/renderer/renderer_lib/shadow.py` holds its library.
- Four determinism modules in `scripts/renderer/tests/` render every tag twice under an audit
  hook (*The render is deterministic and reads only the repo*).
- `scripts/renderer/renderer_lib/placeholders.py` holds placeholder mode: the mode call, the
  three passes and the per-directory key sets (*Placeholder mode*).
- `scripts/renderer/shadow_diff.py roundtrip` builds the placeholder render and the stub render
  with the pinned flux CLI and compares them, and `fluxprobe` checks that CLI on fixtures
  first. CI's `flux_roundtrip` job runs both (*The round trip*).
- The standalone-value guard: `placeholders.py`'s standalone key sets,
  `scripts/renderer/standalone_map.py` and the map it commits, the resolver in
  `scripts/lib/plain_scalar.py`, and the check in `scripts/secrets_mgmt/cluster_vars.py`
  (*The standalone-value guard*).
- `scripts/renderer/renderer_lib/host.py` holds host and package modes, which
  `homelab_render.py host` and `package` run (*Render a host package*).

## The stub form

A stub render never reads a secret. Every key of `secrets/secrets.yml` renders as its
stub instead, which the filter `homelab_secret_stub` builds.

A secret can also live in a file of its own, `secrets/values/<name>.sops.env`
(`secret-rotation.md`, *A secret in its own file*). Where this page says a key of
`secrets/secrets.yml`, such a secret counts too: `scripts/lib/secret_store.py:names` reads
both places.

- A key `K` becomes `stub-` plus `K` with underscores turned to hyphens, such as
  `stub-email`. That shape is a valid DNS label, so a stubbed host name still passes
  `kubectl apply --dry-run=server`.
- `domain` takes no stub and no placeholder, because it is not in `secrets/secrets.yml`.
  The operator ruled on 2026-10-14 that it is a variable, not a secret, and deleted it from
  the store on 2026-10-15. Every render reads its value from
  `estate/vars.yml`.

One more filter serves the stale-stub-file refusal. `homelab_unstubbed_keys` returns the keys
whose value is not exactly its stub. It returns names only, never a value. The names it takes
come from `secret_store.names`, which reads names only, so the ciphertext files are enough. `homelab_render.py cluster --secret-stubs` refuses a stub
file that leaves any key without its stub, and writes nothing (*Write the stub file*).

## Render the cluster tree

`cluster` has two modes, and `--secret-stubs` alone selects between them (C1 *Modes*):

- Without `--secret-stubs`, the render is in placeholder mode (*Placeholder mode*):

  ```bash
  uv run python scripts/renderer/homelab_render.py cluster --out /tmp/r2-render
  ```

- With `--secret-stubs FILE`, the render is in stub mode.

To render the tags in stub mode, write a stub file for the commit and pass it to `cluster`:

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

Every placeholder render also writes the image contexts (D5.4a1, C1 *Cluster output*).
`DIR/images/<name>/` holds one file per file of that image's build context, byte for byte
as `scripts/renderer/builders/image_context.py:context_data` returns it. `DIR/images/tags.json`
maps each name to its content tag, `sha-<12 hex>`, which
`scripts/renderer/renderer_lib/derived.py:content_tag` computes over those files. The renderer
writes the contexts of each role among the render's tags that lists `image_builder_builds`, and
of each role that one of those tags' roles names in `image_builder_uses`, because a consumer reads
only those images. A render
without `--role` therefore writes every one. A `--role` render writes the named builders'
contexts alone, and no `DIR/images/` when it names none (#5374). `--all-images` renders every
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
placeholder-form documents and each secret's ciphertext digest, so they stamp the same value.
`secrets/cluster-vars.source` records the digest of a copied key, and a secret with its own
file digests as that file's ciphertext (`secret_store.digest_lines`).
`docs/deploy/flux-deploy-plane.md`'s *Restart triggers* has the rule.

Every render, in either mode, also labels each PersistentVolumeClaim and Namespace of a
flux-owned tag `kustomize.toolkit.fluxcd.io/prune: disabled`, so Flux leaves the
object in place when it leaves the render (C3 *Prune exemptions*). The label is
inserted as text and moves no other byte. `scripts/renderer/renderer_lib/prune_label.py` holds
the rule.

`cluster --out DIR --shared-only` writes the shared kinds, a root listing them and
`digests.json`, and renders no tag. The publish job calls it when no tag is flux-owned, with
`--all-images`, so the `images` job still finds every context and `tags.json` (#5593). It
takes neither `--role` nor `--secret-stubs`, and either beside it is a usage error. The
`cluster-vars` kind copies the cluster file, `secrets/cluster-vars.sops.env`, byte for
byte. It also copies the file of each secret under `secrets/values/` that a published tag
names, and lists every copy in its `secretGenerator`'s `envs`.

`cluster` exits 2 and writes nothing in seven cases:

- In stub mode, the stub file does not stub every key of `secrets/secrets.yml`. The
  message names the keys, never a value. Write a fresh stub file for the commit.
- A `--role` names a tag that is not a k8s render target of daniel-box.
- A directory it would write under `DIR/cluster/` already holds files from an earlier
  render, or `DIR/flux/`, `DIR/digests.json` or `DIR/images/` does.
- A render that writes the bundle cannot read the cluster file. The bundle always carries
  the `cluster-vars` kind, so the render refuses rather than publish without it.
- A render that writes the bundle cannot read a SOPS manifest that a published tag's role
  lists.
- A tag to render is named `homelab`, the root Kustomization's name, after a member of
  `SHARED_KINDS`, or ends in `-deferred` (C3 *Reserved names*). An all-tag render refuses it
  too.
- The `dependsOn` edges a bundle render generates form a cycle
  (`docs/deploy/flux-deploy-plane.md`, *Ordering: `dependsOn`*).

It exits 1 when a template fails to render, and it writes nothing then either. It also exits
1 when a SOPS manifest lacks `kustomize.toolkit.fluxcd.io/substitute: disabled`, and when a
flux-owned tag's restart target names no rendered workload or reads a secret key that
`cluster-vars.source` does not record and no file under `secrets/values/` holds. A placeholder render exits 1 in three more cases: an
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
- `hosts`, one entry per `hosts/<host>/vars.yml`, holding that host's literal
  `server_ip`, `compose_services`, `claude_agent_ssh_login_enabled`, `ssh_host_ed25519_key`,
  `render_gid` and `claude_code_triage_enabled` (`scripts/lib/render_context.py:_hosts`). `group_vars`' `k8s_pi_client_ip` reads
  `hosts['daniel-pi'].server_ip`, so it is daniel-pi's address, not daniel-box's.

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

ADR-0046 rules that a Python builder renders each role's manifests, and that Jinja keeps the
text payloads. `scripts/renderer/renderer_lib/cluster.py:render_tag` renders a role through
its `k8s/roles/<role>/builder.py` (`scripts/lib/repo_paths.py:has_builder`). A role with no
builder renders nothing, and `render_tag` refuses one that declares manifests, claims or
Secrets. Everything after `render_tag` reads the builder's text: the restart stamp,
placeholder passes 2 and 3, the secret rules, the bundle and the round trip. The
`no-role-ships-a-manifest-template` census row (`tests/repo/census_rows/test_census_rows_roles.py`)
refuses a YAML template under a role's `templates/` outside `templates/config/`.

- **The contract.** `builder.py` defines `manifests(ctx)`, which returns each manifest file's
  documents, keyed by file name. `ctx` is the render context
  (*The render context*). A name that no layer supplies is a `KeyError`, which fails the
  render as a strict undefined does. `scripts/renderer/builders/role.py` runs the file through
  `scripts/renderer/builders/isolation.py:run_builder` and writes each file's text.
- **The parts.** A builder too long for one module splits into parts under
  `k8s/roles/<role>/builder_lib/`, which `builder.py` and each other import relatively, as
  `k8s/roles/observability/builder.py` does. The functions and constants that
  `scripts/lib/repo_paths.py:BUILDER_ENTRIES` and `BUILDER_CONSTANTS` name stay in
  `builder.py`, because their readers look for them in that file alone, and
  `scripts/renderer/builders/isolation.py:run_builder` refuses a part that defines one.
  `run_builder` imports the parts in a child process, with no bytecode cache. A tool that reads
  a builder's source reads every file `scripts/lib/repo_paths.py:builder_files` names.
- **The Jobs.** A builder that defines `verify(ctx)` writes the role's `<tag>-verify` files
  with it, in the shape `manifests` returns, and `precheck(ctx)` writes `<tag>-precheck`.
  The files are unlabelled, and each Job runs `k8s_python_image`.
  `scripts/renderer/renderer_lib/ordering.py:ships_jobs` reads the builder's syntax for the
  function, so the publish census allows `<tag>-verify` without a render.
- **The claims and declared Secrets.** `k8s_claims` and `render_secrets` stay role defaults.
  `scripts/renderer/builders/role.py:tag_files` writes a builder role's
  `claim-<name>.yaml` and `secret-<name>.yaml`.
- **The constants.** A builder states what a reader needs without a render as a literal at
  its top level, which `scripts/lib/repo_paths.py:builder_constant` reads from the file's
  syntax. `OMITTED_DEFAULTS` lists the shared default files the role does not write, and
  `PRUNE_LABEL = False` keeps `homelab/role` off its documents. `ROLLOUT_TIMEOUT` is
  the timeout of its Kustomization, and the builder passes the same value to
  `progressDeadlineSeconds`. `NO_RESTART` and `OUTSIDE_SECRETS` steer the restart annotation, and
  `docs/deploy/flux-deploy-plane.md`'s *Restart triggers* has their rule. A value that is no literal
  is refused.
- **The file list is what the builder returns.** `render_tag` refuses a builder that leaves
  out a `service.yaml` or `ingressroute.yaml` its entry earns, because the docs generators and the
  traefik edge read the entry. `OMITTED_DEFAULTS` drops one. A lever that adds
  or drops a file is a branch in `manifests`, as authelia's three are.
- **The deferred files.** A builder that defines `deferred(ctx)` writes the role's
  `<tag>-deferred` files with it, in the shape `manifests` returns. The render refuses one
  that returns no file, or a file `manifests` writes too. flux, headlamp, pihole and
  netpol-baseline defer files. A deferred file is the builder's YAML dump, as every other
  file is.
- **The shared shapes.** `scripts/renderer/builders/workload.py` holds the workload shell,
  the hardened container security context, container resources, the node preference, the
  required node pin and the linuxserver.io env.
  `scripts/renderer/builders/edge.py` holds a Service, the default Service and IngressRoutes
  of an entry, the Service and EndpointSlice of a `host_backed` entry, the monitoring route
  and the caller fence. A role's second monitoring route, with its own path and sources,
  takes a `door` suffix.
  `scripts/renderer/builders/edge.py:default_ingressroutes` takes a role's own Middlewares,
  and adds a public route with no forward-auth for each of the entry's
  `bridge_bypass_prefixes`. Its `rate_limit` names a route's own rate-limit profile, and
  its `native_lb` sends a route to the Service's cluster IP.
  `scripts/renderer/builders/edge.py:ingressroutes` writes the
  host routes to a Service the entry does not name, in a namespace the caller gives, as the
  `observability` builder does for Grafana.
  `scripts/renderer/builders/edge.py:route_tls` writes the `tls` block of a route that a
  builder writes whole, as the `vaultwarden` builder does for its probe route and the
  `observability` builder for its two LAN doors.
  `scripts/renderer/builders/route_copies.py:route_copies` writes the copies of the
  Middleware and TLSOption objects that a namespace with its own routes needs, because
  Traefik resolves each in the route's own namespace, and
  `scripts/renderer/builders/route_copies.py:origin_pull_ca_secret` writes the CA a
  namespace with a public route needs. `scripts/renderer/builders/edge.py:service` takes a
  `namespace` for a Service outside `k8s_namespace`.
  `scripts/renderer/builders/crowdsec.py` holds the CrowdSec agent's init containers,
  sidecar and volumes. `scripts/renderer/builders/wireguard.py` holds the Mullvad
  WireGuard sidecar that qbittorrent and slskd run, with its netns-reset ConfigMap, its two
  volumes and the sysctl it needs. `scripts/renderer/renderer_lib/digest_job.py` holds the
  digest-named Job and its ServiceAccount, and
  `scripts/renderer/renderer_lib/digest8.py:digest8` is the digest a Job's spec carries.
  `scripts/renderer/builders/servarr.py` holds the \*arr Deployment, its exportarr
  sidecar, the Allowed Hosts env, and arr-notification's Secret and seed Job. `tests/repo/_builder_shape_rows.py` holds four census rows that read each
  builder's syntax tree. A container `securityContext`,
  container `resources` or LSIO `PUID`/`PGID` entry written as a literal dict fails its
  row, as does a Deployment or DaemonSet that writes a field `spec_shell` or `pod_shell`
  owns. A root container's `securityContext` stays literal.
- **A verify Job reads the builder's documents.** `render_tag` passes `verify` and
  `precheck` the variable `manifests_documents`: each manifest file's documents as the
  builder wrote them, without the `homelab/role` label.
  `scripts/renderer/builders/role.py:tag_files` takes them from the same two builds as the
  files, with each secret key as Flux's `${key}`, so a digest of a Secret is the same in the
  placeholder render, the stub render and both round-trip passes. A Job that takes its name from the objects it
  checks digests `ctx["manifests_documents"]["<file>"]`. observability's verify Job digests
  `collector.yaml` that way, headlamp's digests its fence and its Deployment, and
  media-volume's digests its PersistentVolume and StorageClass. The `crowdsec` verify Job and
  pihole's guard and gravity Jobs digest their pod's Secrets too, through
  `scripts/renderer/renderer_lib/digest_job.py:roll_digest8`, which adds the
  ciphertext digest of each key whose `${key}` the Secret holds.
- **Secrets.** `scripts/renderer/builders/secret_ref.py:SecretRef` carries each secret key's token
  into a builder, and never its value. A bare f-string field is the only thing that gives
  its text. `str()`, `%`, a string method, `+`, a comparison, a truth test, a format spec
  and a slice each raise, in the builder and in any function the secret is passed to, so a
  direct misuse fails the render with a `TypeError` at the line that did it. The text an
  f-string writes is a plain string, which the type no longer holds. The render checks that
  text in the result, and no check reads the builder's source. Each call of `role.build`
  runs the builder twice, each time in a forked child process
  (`scripts/renderer/builders/isolation.py:run_builder`), and neither child is handed a
  secret's value. Build A hands each secret a token of 24 lowercase letters, and build B
  hands each a token of 70 characters: digits, uppercase letters, `-` and `_`, with a
  double quote, a backslash, a single quote and a space at fixed inner positions
  (`scripts/renderer/builders/secret_tokens.py`). A secret that passes through `to_json`,
  `json.dumps`, a shell or YAML quoting step, or a slice shorter than 70 characters
  is no whole token in build B, so the two builds differ. Each child hands its documents
  back as JSON. The parent checks their shape, puts each secret's value in place of each
  whole token, dict keys included, and refuses the role if the two results differ. The
  refusal names the file and the path of the first difference and prints no value. So in
  what ships, each secret appears whole or not at all, and nothing else in the output
  depends on a secret's value or length. A patch a builder makes, such as
  `cp.deepcopy = flip` or a change to how Jinja or the YAML writer treats text, stays in its
  own process and reaches no other role and no writer. A patch that transforms the role's
  own secret makes the two results differ, whichever route reached it.
  A library module under `scripts/renderer/builders/` has no check of its own: the check
  covers it through each role that calls it, because a shape that transforms a secret ships
  different text in that role's two builds.
  The operator ruled on 2026-12-16 that the rendered result is checked, not the builder's
  source, and on 2026-12-17 that the static check of the source is deleted. Four things
  ship unchecked, and each is accepted: a secret replaced by a constant; code no render
  reaches, such as a library function no role calls; a builder that walks the stack or the
  heap to its parent's memory, which holds a sentinel or a stub in the cluster render and
  never a real secret; and a tiny answer derived from a token, such as one bit of a hash or
  which of two secrets sorts first.
  `scripts/renderer/tests/builder/test_builder_secret_tokens.py` runs each such route
  through `role.build`, and `test_builder_isolation.py` renders a clean role before and
  after a patching one and compares the two. The text `payload` returns holds a token for
  each secret its template names. A builder that parses or hashes a rendered file renders
  it with `scripts/renderer/builders/payload.py:public_payload`, which fails on a template
  that names a secret key, as the monitor-bridge builder does for its env file and the
  observability builder for each config it checksums.
- **Payloads.** A config file or a script stays a Jinja template under the role's
  `templates/config/`, because its comments and layout are part of the value.
  `scripts/renderer/builders/payload.py:payload` renders one with the role's context, inside
  the builder's child, where each secret is a token. No check reads a payload template's
  source: a template that transforms a secret makes the two builds differ, so the role is
  refused. authelia's `configuration.yml` and `users_database.yml` are payloads, and they
  name secrets. A file under a role's `files/` that must not be
  rendered, such as a script whose braces Jinja would eat, is read with
  `scripts/renderer/builders/payload.py:role_file`. It strips the trailing whitespace
  unless the caller passes `rstrip=False`, as a Job's script does. A read of another
  role's file is written in the role's own `builder.py`, with a literal path and `role=`,
  because `scripts/lib/k8s_lookups.py:cross_role_files` finds that edge by the call's
  text. A binary file, such as an icon for a
  ConfigMap's `binaryData`, is read with
  `scripts/renderer/builders/payload.py:role_file_base64`. A file the role ships and another
  tree owns, such as a script under `scripts/renderer/job_files/`, is read with
  `scripts/renderer/builders/payload.py:repo_file`. A document that is itself a manifest,
  such as airflow's task pod template, is built as an object and written with
  `dump_manifests`.
- **Another role's file.** `role_file` takes `role=` to read a file in a sibling role's
  directory. `scripts/lib/k8s_lookups.py:embedding_sources` lists a role's builder beside its
  payload templates, so `k8s_lookup_map` and `scripts/lib/k8s_role_callers.py:role_callers` find a
  builder's call when its path and role are literals. authelia reads the three CrowdSec
  whitelists this way.
- **A Secret that ships whole.** A `render_sops_manifests` entry of a builder role names a
  file the builder writes. `sops-manifest-entries` and rule 4 read the sentinel render, so they
  hold the entry, and rule 4 refuses a payload template that names a secret with a `.sops.bin`
  file.
- **The label and the text.** Each document gets `homelab/role` from `scripts/renderer/template_filters/role_label.py:label_documents`.
  `scripts/renderer/renderer_lib/manifest_yaml.py:dump_manifests` writes the text: a
  multi-line string is a `|` block, and no scalar folds. A string such as `8080` or `false`
  is double-quoted (`scripts/renderer/renderer_lib/manifest_yaml.py:represent_str`). A
  builder's manifests carry no `#` comment, so a reason goes in the builder source beside
  the field.
- **The readers of a role's render.** `scripts/validate/render_lib/k8s.py` and
  `scripts/diagnostics/probe_lib/health_render.py` find a builder role by `has_builder`, and
  the second reads its objects through
  `scripts/renderer/renderer_lib/cluster.py:RenderedTag.manifest_texts`.
  `scripts/docs/catalog_lib/route_facts.py` reads a builder role's rendered IngressRoutes
  for the same reason: a builder that writes only confined doors, as the `loki-homelab` one
  does, would otherwise read as the entry's default route. `scripts/validate/alert_rules.py`
  reads the two `loki-homelab` ConfigMaps from the render, and the ship censuses of
  `tests/repo/census_rows/test_census_rows_roles.py` read each builder for the files it
  embeds.
  `scripts/docs/catalog_lib/catalog_backup.py` reads the claims a builder role's pods
  mount, and the PVCs it writes, from its stub-mode manifests.
  `scripts/renderer/builders/traefik_writers.py:builder_writes_traefik_crd` reads a
  builder's syntax tree, because the renderer derives the order before it renders a tag. A
  builder writes a Traefik object when it spells a `traefik.io/` `apiVersion` or calls a
  library function that returns one
  (`scripts/renderer/builders/traefik_writers.py:traefik_writers`).
  `tests/deploy/test_k8s_toposort.py::test_the_derived_traefik_edge_agrees_with_the_render`
  holds that reading to the render. The route guards of `tests/k8s/edge/` read a builder
  role's IngressRoutes from its render through `tests/k8s/_manifest_guards.py:_route_files`.
  `scripts/docs/fragments_lib/fragments_hosts.py:read_loadbalancers` reads a builder role's
  LoadBalancer Services from its render.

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

[ADR-0028](../adr/0028-the-renderer-supports-a-closed-jinja-subset.md) specifies the Jinja subset
the cluster render accepts: every filter, test and lookup, and the variable semantics.
`scripts/renderer/renderer_lib/dialect.py` holds the three literal sets. `renderer_env` holds
only those filters and tests and refuses any other lookup, so a template off the list fails the
render with an error naming the construct. To add a construct, add it to the literal, the ADR's
table and a case in `scripts/renderer/tests/_dialect_cases.py`, in one PR.

`scripts/renderer/tests/manifests/test_renderer_dialect.py` compares each construct with its literal, and
holds every template, variable value and render-key value of the k8s roles to the list. Host and package modes
render through `strict_env`, which the subset does not bind.

A template names a file it looks up from its role, never from the tree's root.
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
  is. Every text ends in one newline, after its trailing whitespace is cut. Two sources
  that write the same file stop the render.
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

`scripts/lib/k8s_yaml.py:make_lookup` implements `lookup` for the renderer, and the render guards under
`scripts/validate/` read through it too, so a guard checks the bytes the renderer writes.

## Placeholder mode

Placeholder mode is the mode the publish job runs (C1 *Only placeholder mode publishes*).
`cluster` without `--secret-stubs` renders every secret reference as `${<key>}`, where `<key>`
is the key name in `secrets/secrets.yml`. Flux substitutes the real values at apply time.

`scripts/renderer/renderer_lib/placeholders.py` renders in three passes, because the escape
would also escape a placeholder emitted before it:

1. The context maps each secret key `K` to the sentinel `HOMELAB_SECRET__K__END`. Letters and
   underscores survive `default`, `indent`, `to_json` and `~` intact, and a sentinel is a
   valid YAML plain scalar, so a render the renderer parses itself still parses.
2. In a directory that substitutes, every `$` followed by `$`, by `{` or by a sentinel becomes
   `$$`. Flux reads `$$` as one literal `$`, so every run of dollars survives substitution as
   written. A literal `${HOME}` renders as `$${HOME}`, and a bare `$$` as `$$$`.
3. In a directory that substitutes, every sentinel becomes `${K}`.

The renderer pins no live fact (*The renderer pins nothing*), so every value outside the
secret keys is the same on both sides of a round trip.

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
the five secret rules, and later D2's `postBuild` writer. pihole substitutes, because its
Secret holds keys, and `pihole-deferred` does not. At `65b52ff2f`, 46 of the 61 directories
substitute.

### Every tag renders in placeholder mode

Placeholder mode renders every tag it is asked for, as stub mode does. R2's PR 9 deleted the
set of tags it skipped, `PLACEHOLDER_DEFERRED`, so a tag that cannot render with sentinels
fails the render instead of being left out. The set's last member was `home-assistant`, whose
`from_json` parse of `google_assistant_service_account` raised on a sentinel until R2's PR 5
moved that key into a Secret of its own.

A `<tag>-deferred` directory is a different thing: it holds the files a role's builder
writes from `deferred(ctx)`.

### The five secret rules

`scripts/renderer/renderer_lib/secret_checks.py` runs five rules after every placeholder
render, before anything is written. The rules are enforced with no exemption list: any
violation makes `cluster` exit 1. Each line names the
rule, the tag, the file, the document as `Kind/name` or the refused form, and the key.

| Rule | Reads | Refuses |
|---|---|---|
| `known-key` | the output of a directory that substitutes | a `${NAME}` whose name is not a key of `secrets/secrets.yml` |
| `no-bare-dollar-brace` | the output, read as Flux reads it, each `$$` paired first | a `${` that is not a placeholder of pass 3, and a sentinel fragment in any directory |
| `confined-to-secret` | the kind of each rendered document | a placeholder outside `kind: Secret`, except `email` (`PLACEHOLDER_ANYWHERE`) |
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

No rule reads a template's syntax tree. The operator ruled on 2026-12-17 (#11188) that the
scan of the templates is deleted and the payload templates that name a secret stay as
they are. A payload template renders through `payload()` in its builder's child, so one that
transforms a secret, as `{{ K | upper }}` does, makes the two builds differ and the role is
refused. A transform that leaves a token unchanged, such as `trim` or `indent` on a
single-line key, ships the secret whole and without the transform. Two more things ship
unchecked, as ADR-0046 accepts: a secret replaced by a constant, as `{% if K == 'x' %}`
does, and a branch no render reaches.

A build's Dockerfile and context templates render in the parent, so no token stands in for a
secret there. `task_inputs.site_variables` leaves every secret key out of their variables,
and a template that names one fails to render.

Until R2's PR 9, the ratchet `KNOWN_VIOLATIONS` held every violation the first fleet render
found and the tree still had. An entry that no longer matched failed the check, so the set
shrank only through fixes, and PR 9 deleted it once it was empty. Admitting a violation now
means changing the rule itself. R2's PRs 6 and 7 removed rule 4 on pi-peer-backup's and authelia's Secrets and the template
scan's `indent`s on their keys, by moving each key into a Secret of its own. R2's PR 4 removed qbittorrent's two `trim`s and
mosquitto's `string`, and `secret.py set` refuses a hash that holds a colon.
R2's PR 5 removed Home Assistant's two entries, the `from_json` parse and
the Secret that embedded its output through `indent`. R2's PR 3 removed the 24 truthiness
tests, each now `{% if K is defined %}`. Domain PR 2b removed the `hash('sha1')` on
Prometheus's config block, which output `domain`
([#4952](https://github.com/DanielH2018/server/issues/4952)), by publishing `domain`.

Rules 1 to 3 must find their named members, so a rule that stops matching cannot pass: rule 3
`${email}` in traefik's `traefik-static` ConfigMap, rule 1 a placeholder in authelia's config
Secret, and rule 2 the escaped `$${` in qbittorrent's `qbittorrent-netns-reset` ConfigMap. Rule 4
takes its names from the files, so it has no list to hold. A `--role` render asserts a member only
for the tags it rendered. Rule 5 reads the whole tree of defaults and vars files on every run.

`scripts/renderer/tests/secrets/test_renderer_secret_checks.py` holds each rule's `_is_clean` and
`_is_flagged` pair, and `test_renderer_secret_checks_tree.py` the fleet render and the named
members.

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
| `home-assistant` | `google-sa-secret.yaml` | `home-assistant-google-sa` | `google_assistant_service_account` |
| `pi-peer-backup` | `ssh-key-secret.yaml` | `pi-peer-backup-ssh-key` | `pi_peer_backup_ssh_key` |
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
A branch no render reaches goes unchecked, one of the losses ADR-0046 accepts, and a `--role`
render checks only the tags it rendered, which CI's full render covers.

## The round trip

`shadow_diff.py roundtrip` proves that Flux's substitution of the placeholder render gives the
stub render back, object for object. `scripts/renderer/renderer_lib/roundtrip.py` holds its
logic. It renders the requested tags in placeholder mode and in stub mode under `--out`. Then
it builds every directory of each render with `flux build kustomization <dir> --dry-run`,
through a throwaway Flux Kustomization:

- **Placeholder side, a directory that substitutes.** The Kustomization carries every key's
  value inline in `postBuild.substitute`, and the build adds `--strict-substitute`.
- **Placeholder side, a directory that does not substitute.** No `postBuild`, so the
  comparison proves the renderer escaped nothing there.
- **Stub side.** No `postBuild`, so nothing is substituted.

`flux build` runs the controller's own substitution per resource and serialises both sides
with the same code. `roundtrip` therefore compares the two outputs byte for byte, and names
the first object that differs. It prints no file content.

It runs two passes:

1. **Each key's R1 stub**, on both sides.
2. **Every key outside the standalone-value guard `0123`**, on both sides, and every other key
   its R1 stub. A key is inside the guard when the guard's map names it under any tag. The
   stub side is a stub-mode render with those keys set to
   `0123`, so Jinja writes the template's quotes around it there. Flux drops them on the
   placeholder side (*What the pinned flux CLI does*). A difference therefore marks a
   standalone use of a key that the guard does not cover anywhere. The pass cannot see a
   missed site of a key that is mapped under another tag, such as a new standalone
   `${email}`, because that key keeps its stub fleet-wide. The coverage test catches that
   one (*The standalone-value guard*). `--guard-map FILE` reads another map than the
   committed one, so `{}` sets every key to `0123` again.

One thing is left out of the comparison, by count, and nothing else: the files a role's
`render_sops_manifests` names. Placeholder mode emits no document for them, and each stub
render drops the same files. Each pass counts the documents it dropped and fails unless the
count equals the number of entries in the tags it built. Until R2's PR 9 the round trip also
left out the documents a `KNOWN_VIOLATIONS` entry of rules 1 to 4 named. The last was
authelia's `Secret/authelia-config`, compared since R2's PR 7 moved its multi-line key out.

Every `checksum/...` pod annotation is compared. Until domain PR 2b the round trip also left
out observability's five `checksum/config` annotations, because Prometheus's hashed config
held `${domain}`. No hashed config holds a placeholder since `domain` was published, so a
placeholder that reaches one is a difference.

Each pass prints a summary line, such as `roundtrip: 58 tags, 4 deferred directories, 47
substituting, 450 objects, 0 differences, 4 documents in render_sops_manifests, with each
key's R1 stub`. `roundtrip` exits 0 only when both passes find no difference and the
exclusion count holds.

It needs the pinned flux CLI. daniel-box has none, so it runs in CI's `flux_roundtrip` job.
Where `flux` is not on `PATH`, it exits 2 and reports no pass. It also exits 2 when a render
fails or no rendered directory substitutes, because nothing would pass through Flux's
substitution. A setup failure therefore never exits 1, the code CI's red half requires. `--red-proof` changes one key's
substitute value by one byte in the first pass, so a working round trip must exit 1. The CI
job runs it that way too, and fails unless it does:

```bash
uv run python scripts/renderer/shadow_diff.py roundtrip --out /tmp/r2-roundtrip \
  --role configarr --role scrutiny --role home-assistant
```

The CI job round-trips every tag in both passes, with no `--role`. That covers `home-assistant`, `pi-peer-backup`, `qbittorrent` and `authelia`, which
carry the four `render_sops_manifests` entries.
Its red half runs on `configarr`, `scrutiny` and `home-assistant` only, because one changed byte
is all it has to show. The job also round-trips `traefik` with `email` dropped from the guard's
map under every tag, and fails unless that run exits 1 and names `Deployment/homelab/traefik`.
That proves the second pass still sees a standalone use the map does not cover:

```bash
jq 'map_values(map(select(. != "email")))' \
  scripts/renderer/job_files/standalone_secret_keys.json > /tmp/guard-map-without-email.json
uv run python scripts/renderer/shadow_diff.py roundtrip --out /tmp/r2-roundtrip-map \
  --role traefik --guard-map /tmp/guard-map-without-email.json
```

### What the pinned flux CLI does

`shadow_diff.py fluxprobe` builds small fixture directories with the flux CLI and fails
unless each expected output appears. CI runs it before the round trip, against the same
pinned binary, so a pin bump that changes one of these behaviours fails there first. With
`--red-proof` it also expects one output no fixture yields, and CI requires that run to exit
1. `scripts/renderer/renderer_lib/flux_probe.py` holds the fixtures.

Measured on CI run 38426501907 with flux v2.9.6:

- `$${HOME}` comes back as `${HOME}`, and `$$$`, which pass 2 writes for a bare `$$`, as `$$`.
- `$$$$$${x}`, which pass 2 writes for a literal `$$${x}`, comes back as `$$${x}`.
- `$$${K}`, which passes 2 and 3 write for a `$` directly before a secret reference, comes
  back as `$` plus the value.
- `${HOME}` in a directory built with no `postBuild` comes back unchanged.
- A variable absent from `postBuild.substitute` fails the build under `--strict-substitute`.
- **A `stringData` value written `"${probe_n}"` comes back as the integer `83` for
  `probe_n=0123`, and as the YAML `bool` value `true` for `probe_n=true`.** Flux substitutes
  into a resource it has already serialised, without the template's quotes. An all-digit or
  `true` value therefore changes type wherever it stands alone in a field. The probe asserts
  both results. A bump that keeps the quotes fails it, and the round trip's second pass can
  then go.
- **No template shape keeps a standalone value a string.** CI run
  [38432848015](https://github.com/DanielH2018/server/actions/runs/38432848015) built
  `0123`, `true`, `yes`, `1e3` and `null` through a double-quoted, a single-quoted and a
  `|-` block field, and through a bare `${v}` whose substitute value carries its own double
  quotes. Every one came back typed, as the integer 83, `bool`, `bool`, the integer 1000 and
  null, except
  `yes` with its own quotes, which stayed a string. Only text around the placeholder, as in
  `"x-${v}"`, kept all five strings, and that text changes the value. The probe behind it
  was not merged.
- A bare `n` as a key of `postBuild.substitute` defines no variable `n`. Go's YAML 1.1 reader
  takes the unquoted key `n` for `false`, so the probe names its variable `probe_n`.
- **The probe holds the guard's resolver to the CLI.** It builds each value of
  `RESOLVER_CORPUS` as a standalone `stringData` field. A value counts as kept only when it
  comes back as the identical string. Measured with v2.9.6 on 2026-10-13, `2001-12-14` came
  back as the string `2001-12-14T00:00:00Z`, and `.inf` failed the build. The probe fails when
  the resolver passes a value the CLI does not keep. It also fails when the resolver refuses
  a kept value outside `FLUX_KEEPS_BUT_REFUSED`, and when a member of that set stops being
  kept. The set holds `1:20`: the CLI keeps it, and PyYAML reads it as the integer 80.
  `--red-proof` reads the set as empty, so `1:20` fails too.

## The standalone-value guard

A *standalone use* is a placeholder that is the whole scalar of a field, such as
`email: ${email}` or `account: "${mullvad_account}"`. Flux substitutes without the template's
quotes, so it types a standalone value by its text (*What the pinned flux CLI does*). A value
such as `0123`, `yes`, `1e3`, `null` or `2001-12-14` stops being the same string. In a
Secret's `stringData` the apply then fails, and elsewhere the object changes meaning. No
template shape fixes it, so the guard checks the values where the cluster file is written.

- **The renderer names each key's standalone uses.** After pass 3, `placeholders.py` parses
  every document of a directory that substitutes. A key joins the directory's standalone key
  set when its `${K}` is the entire parsed value of a scalar, in any quote or block style.
  `x-${K}`, or a placeholder inside a block that holds more text, is not standalone.
- **The map is the round trip's list of guarded keys.** `standalone_map.py` writes
  `scripts/renderer/job_files/standalone_secret_keys.json`, which maps each deploy tag to the
  sorted keys standing alone in its directories, every one of them. `shadow_diff.py roundtrip`
  reads it in its second pass, where a key the map names keeps its R1 stub (*The round trip*).
  To regenerate it, run `uv run python scripts/renderer/standalone_map.py` and commit the file.
- **`cluster_vars.py write` checks the values.** It reads the standalone key sets from a
  placeholder render, not from the map, and refuses a referenced key whose value the resolver
  refuses. It prints key names and never a value.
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
  `render_sops_manifests`.
- **The guard is enforced with no exemption list.** Every key with a standalone use is in
  the map. R2's PR 9 deleted `GUARD_DEFERRED`, the set of keys the guard skipped. Its last
  member was `mullvad_account`, whose real value is all digits, until R2's PR 7b moved that
  key into the dedicated Secret `qbittorrent-mullvad-account`, which placeholder mode leaves
  out.
- **The coverage test**, `scripts/renderer/tests/bundle/test_renderer_standalone_map.py`, renders the
  fleet in placeholder mode and holds the committed map equal to it. It also fails on a
  mapped key absent from `secrets/secrets.yml`. Its named members are `email` and
  `wireguard_interface_private_key`, mapped under `traefik` and `qbittorrent`.

A value inside longer text has no standalone use, and `cluster_vars.py write` judges it where
the render places it (`cluster_vars.py:placement_problems`):

- **Flux's `kustomize-controller` serialises each resource again before it substitutes.** The
  resource goes through JSON and go-yaml v2, which picks each string's scalar style itself
  and folds a long scalar at 80 columns. The template's quotes are gone by then: a template's
  `'requirepass ${K}'` reaches substitution as the plain scalar `requirepass ${K}`. Quoting
  the placeholder therefore protects nothing, and only a multi-line string, which go-yaml
  writes as a `|` block, keeps a ` #` or `: ` in the value as text.
- **The check substitutes the value into that serialisation, parses it, and compares.**
  `scripts/renderer/renderer_lib/flux_substitution.py:breakages` substitutes every key of a
  resource at once into `manifest_yaml.dump_as_flux`'s text. The result must parse to the
  placeholder resource with each reference replaced in its strings. A ` #` that cuts the
  value short, a `: ` that fails the build, a `'` in a single-quoted scalar and trailing
  spaces where a scalar folds all differ, with no list of characters. On every placement in
  nine roles' renders, it broke exactly the values the pinned `flux build` broke.
  `fluxprobe` holds it to the pin: it builds a plain, a single-quoted, a folded and a block
  field with a breaking and a sound value each, and fails when `breakages` disagrees with
  the CLI on any of them.
- **Only a new or changed value is refused.** A value equal to the cluster file's live value
  only warns, so one live value cannot block an unrelated rotation. A changed field that
  holds several keys names the keys of each smallest set whose values alone change it, the
  other keys left as placeholders. A sound rotation in that field is therefore not blocked
  by a live value that breaks it, nor by a ` #` that two other values form together. Each
  line names the key, the field and the resource, never the value.
- **It judges Flux's layer only.** A value Flux publishes whole can still break a config
  file held in a string, such as a `'` inside authelia's single-quoted `hmac_secret`. The
  app parses that layer, and the check does not read it.
- **A URL is the one app layer the write reads.** `cluster_vars.py:url_problems` refuses a
  new or changed value that holds `@`, `:`, `/`, `?`, `#` or `%` where the render places its
  key inside a URL, because the app would read the character as the URL's own syntax. A
  reference sits inside a URL when a `scheme://` precedes it in the same run of text, up to
  whitespace or a quote. The operator ruled on 2026-12-17 to refuse these six characters
  rather than percent-encode them. A key referenced after the URL's `?` sits in its query
  string, where `&`, `=` and `+` are refused too; in a path or a host they pass. A live value
  only warns, as above, and every one of these characters passes for a key placed outside a
  URL.

When `cluster_vars.py write` refuses a key, it writes nothing, so the cluster file and the live
objects keep their old values. The operator ruled on 2026-10-13 what follows: rotate the
value to one that stays a string (**operator-only**), or move the key into a dedicated
SOPS-encrypted Secret, as `mullvad_account` has. Then write the cluster file again.

## The renderer pins nothing

No value a k8s template reads comes from live state, so the renderer gives no fact a fixed
stand-in. Target slice R3 removed the three live reads: pi-peer-backup's host key, n8n's
registry digest and authelia's password digests. The stub file holds exactly R1's secret-key
stub map plus the sentinel `homelab_secret_stubs`, and a placeholder render overrides only
the secret keys.

Two checks hold this:

- `scripts/renderer/tests/bundle/test_renderer_stub_file.py` requires the stub file's key set to be
  the secret keys plus the sentinel. A stub writer that adds one other key fails it.
- `scripts/renderer/renderer_lib/dialect.py` refuses every lookup plugin but `file`,
  `template` and `vars`, so a template cannot shell out with `pipe` or query the cluster
  (`scripts/renderer/tests/manifests/test_renderer_dialect.py::test_an_off_the_list_lookup_fails_the_render_and_the_census`).
  A `vars` lookup reads only the variable layers, and every layer comes from the tree.

A value a template needs from the cluster has no way in. Move it into the tree instead: a SOPS
key, a committed file, or a value `task_inputs.built_image_tags` computes from the tree.

## Stub output is never published

A stub render is a comparison input. Nothing may push it as the cluster artifact, because
every secret key in it holds a stub, not a value the workload can use.
The plan's section *Stub output is never published* names the guards later slices add.
A publish job states its mode by passing no `--secret-stubs` (C1 *Only placeholder mode
publishes*).

## Write the stub file

The file is a function of the git tree alone, so an agent, CI and the operator write the
same bytes for one commit. It reads only the key names of `secrets/secrets.yml`, which
SOPS leaves in plaintext, and decrypts nothing.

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
`scripts/renderer/renderer_lib/shadow.py` build the same lines for R1's determinism tests.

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
subcommand prints the rest and exits 2. The job fetches `dyff` through
`.github/actions/pinned-tool`, pinned by version and sha256. The job sets
`continue-on-error: true` and no ruleset requires it, so it blocks nothing. A reviewer reads
the printed diff before merging a change to the renderer or to a package it imports.
`renovate.json` disables automerge for `jinja2`, `pyyaml` and `markupsafe`, the dependency
closure of the renderer, so a bump of one waits for that read.
`scripts/tests/test_renovate_renderer_closure_no_automerge.py` holds the rule to the imports
of the renderer and to `uv.lock`. The operator ruled on 2026-11-07 that the job stays
advisory and that these bumps never automerge.

## The render is deterministic and reads only the repo

Four test modules prove R1's exit criterion 2: `test_renderer_determinism_0.py` to
`test_renderer_determinism_3.py` in `scripts/renderer/tests/`. Module `k` takes the tags at
positions `k`, `k + 4`, ... of the sorted `render_targets` list, so the parts stay balanced as
tags join. It writes the stub file and renders its tags twice, each time in a subprocess with
a different `PYTHONHASHSEED`, and requires the two trees to be identical. Module 0 also fails
when a module for one of the four positions is missing.

The split is four because of CI time. A module runs about 3.4 times slower on the CI runner
than serially on daniel-box. The two-module split of 2026-10-13 took 28.0s per module in CI
against 8.2s locally. Three parts were projected at 20.3s, over R1's 20s budget, and four at
about 16.6s. `PARTS` in `scripts/renderer/tests/_render_audit.py` is the modulus, and changing
it means adding or removing modules to match.

Each subprocess runs `scripts/renderer/tests/_render_audit_child.py`, which installs an audit
hook before it imports the renderer. The hook ends the process on any file open outside the
repo, the output directory, the stub file and the interpreter's prefixes, and on any
`socket.connect`. `/dev/null` is the one device it allows. It also ends the process on any
program start, because a child process reads the host without an `open` in the process the hook
watches. The hook lives in a subprocess because Python cannot remove an audit hook, and one
installed in an xdist worker would outlive the test.

The same subprocess sets `sys.modules['ansible'] = None`, so `import ansible` raises wherever the
renderer reaches for it, and the four modules together render every tag that way.
`tests/repo/census_rows/test_ansible_core_census.py` reads every tracked Python file for an import of
`ansible`, executed or not, which holds the validator and the host packages to the same rule.

In CI, each module writes one `digest_line` per directory it rendered to two places. Each
pytest shard uploads a `render-digests-shard<n>` artifact holding each as a line
`render digest at <sha> (position <k> of 4): <line>`, which `gh run download` fetches. The job
log carries only one count line per shard. The job summary carries the lines under a `render
digest at <sha>` heading, but only a signed-in viewer can read it, and `gh` has no API for it.

The artifact's lines take a path of their own, because CI runs each shard under xdist. A test
runs in a worker, and only the controller sees the whole session. So the test records its lines
on its report with `record_property`, xdist carries the report back to the controller, and the
`pytest_terminal_summary` hook in `scripts/renderer/tests/conftest.py` writes them to the file
`RENDER_DIGEST_FILE` names.
`test_renderer_digest_log.py` runs a pytest session of its own under `-n 2` to prove that path.

A directory's line depends on its own files alone, so the four modules' lines together hold
every directory, whichever shards the modules ran on. None writes the `total` line. On a pull
request the SHA is a synthetic merge commit, so compare the lines from the push run on master.
To check them on daniel-box, render that commit in full and diff its `digest` against the
artifacts. Replace `<run>` with the push run's id, which `gh run list --branch master --event push
--commit <sha>` prints.

```bash
uv run python scripts/renderer/shadow_diff.py stubs --out /tmp/r1-stubs.yml
uv run python scripts/renderer/homelab_render.py cluster --out /tmp/r1 \
  --secret-stubs /tmp/r1-stubs.yml
uv run python scripts/renderer/shadow_diff.py digest /tmp/r1 | grep -v '^total ' \
  | LC_ALL=C sort > /tmp/r1-box.txt
gh run download <run> --pattern 'render-digests-*' --dir /tmp/r1-digests
cat /tmp/r1-digests/*/render-digests.txt | sed 's/^[^:]*: //' \
  | LC_ALL=C sort > /tmp/r1-ci.txt
diff /tmp/r1-ci.txt /tmp/r1-box.txt
```

The `diff` must print nothing, and both files must hold one line per directory.

## What the render does not cover

A cluster render covers each role's applied directory, its deferred directory and its claim
files, and the shared kinds such as `homelab-namespace`. Files on a host are outside it, and
they belong to the host plane (*Render a host package*).

## Render a host package

Host mode renders one host's package, and package mode renders one shared package. Each reads the
source tree under `hosts/`: `<host>/`, `packages/<name>/`, `components/<name>/`, `lib/` and
`keys/`.

```bash
uv run python scripts/renderer/homelab_render.py host --host daniel-pi --out /tmp/h3
uv run python scripts/renderer/homelab_render.py package --name homelab-updater --out /tmp/h3
```

- `host` reads `hosts/<host>/package.yml` and writes `DIR/hosts/<host>/`.
- `package` reads `hosts/packages/<pkg>/package.yml` and writes `DIR/packages/<pkg>/`.
- Each writes `root/`, the file tree the package installs, and `nfpm.yaml`, the spec the
  builder runs `nfpm package` on.
- A missing spec, a key the renderer does not know, a destination that is not a plain
  absolute path, two files with one destination, or an existing package directory under
  `--out` exits 2 and writes nothing. A template that fails exits 1 and writes nothing.

A package spec lists its `components`, its `depends`, and optionally a `description` and files
and defaults of its own. A component is a directory under `hosts/components/` with a
`component.yml`, which holds a `defaults:` map and a `files:` list. Each file entry names a
`src` relative to the component, a `dst` and an octal `mode`, 0644 by default. The mode is a
quoted string such as `"0755"`: YAML loads an unquoted `0755` as the integer 493, so the
renderer refuses an integer. A `src` that ends `.j2` renders through the strict environment
cluster mode uses. Any other `src` is copied byte for byte.

A file entry may name `lib: NAME` instead of a `src`. It copies `hosts/lib/NAME`, a script
several packages ship, byte for byte. `NAME` is a plain name, and the file must resolve inside
`hosts/lib/` through any symlink. It is the one source outside the component that an entry may
name.

A component may name the `checks:` its timers run. The host package installs them as the list of
what should report to Prometheus (`docs/monitoring/alerting/alert-plane-rules.md`, *The installed
check list*).

A package spec may also list `maintainer_scripts`: any of `preinst`, `postinst` and `prerm`.
Each renders from `hosts/lib/maintainer-scripts/<name>.j2` with the package's context plus
`package_units`, the unit files the package installs directly under
`/usr/lib/systemd/system/`. The render writes it to `DIR/<package>/scripts/<name>`, mode 0755,
outside `root/`, and `nfpm.yaml`'s `scripts:` names it. Only a host package may list
`preinst`, because it refuses a hostname mismatch. The maintainer-script lint in
`hosts/lib/tests/host_lib/test_maintainer_scripts.py` holds each rendered script to the line shapes H3's
*Package rules* allow.

A package spec or a component may also carry `units:`, `enable:` and `legacy:`, which feed
the manifest.

- `units:` maps a unit to `{policy: manual}` or `{policy: windowed}`. Reconcile does not
  restart a unit with a policy when its file changes. The unit must be one the host package
  or `homelab-updater` installs, or one the host package drops in on.
- `legacy:` lists the Ansible-era entries reconcile retires: `{path: ...}` or `{cron: NAME,
  user: USER}`. Each value renders with the package's context, so
  `user: "{{ sys_user }}"` becomes the user's name. The render refuses any other kind. Under
  `/etc/systemd/system` it accepts only a drop-in, `<unit>.d/<name>.conf` or the `<unit>.d`
  directory: reconcile removes one, runs `daemon-reload` and restarts the unit it shadowed, and
  has no such hand-off for a unit file there. A shared package refuses a legacy entry, because
  reconcile reads only the host package's manifest.
- `enable:` maps a unit to the target that wants it, such as
  `{homelab-updater.timer: timers.target}`. The render ships the link `systemctl enable`
  writes: a symlink at `/usr/lib/systemd/system/<target>.wants/<unit>` pointing at
  `../<unit>`, as an `nfpm` `type: symlink` entry. systemd adds a `Wants=` only for a unit
  symlinked from a `.wants/` directory, so the render refuses a file entry there. The unit
  may be one `homelab-updater` installs, which is how a host arms the updater's timer. A
  shared package refuses an enable link, for the same reason it refuses a legacy entry.

Host mode writes `/usr/lib/homelab/manifest.json`, mode 0644, into every host package. It is
the manifest `hosts/lib/homelab-reconcile` reads, in the schema that script's docstring
documents. `units` lists every unit the host package and `homelab-updater` install, and every
unit the host package drops a `50-homelab.conf` into, each with its policy or `{}`.
`enable_links` lists each unit the host package's `enable:` maps link from a
`/usr/lib/systemd/system/<target>.wants/` directory. `legacy` holds the rendered entries.
`handoffs` pairs each spec's legacy entries with the units that spec ships, and reconcile keeps
an entry while one of those units failed to start. `reconcilers` is empty until H4. A spec file entry may not install the manifest's path.
The render refuses any manifest that `homelab-reconcile:parse_manifest` would refuse: an enable
link for a unit no package installs or drops in on, or a drop-in on a unit that is not a
service, timer, socket or path.

A host package's context is the host's inventory layers, as
`scripts/lib/render_context.py:render_context` builds them, with `inventory_hostname` set to
the host. A shared package's context has no host_vars layer. The component's `defaults:` map
goes in through the `component_defaults` keyword, beneath `estate/vars.yml`, `k8s/vars.yml` and `hosts/vars.yml`. A host's
value of the same name therefore wins, as it does over a role default. No `ansible_facts`
value is in the context, so a template that reads one fails. A fact a template needs becomes
an inventory variable.

Every host package's `nfpm.yaml` carries `Depends: python3 (>= 3.14)`, because reconcile runs
under `/usr/bin/python3`. Its `version` is `${HOMELAB_VERSION}`, which `nfpm` expands from the
builder's environment, so two commits with the same tree render the same spec. Every package
is `arch: all`. The spec sets `version_schema: none`, so `nfpm` keeps the version as
given. Its default, `semver`, builds `0.5513+gc9db6da8cdee` as `0.5513.0+gc9db6da8cdee`, which
differs from the form the builder publishes.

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

Host mode has no substitution step after it, so it renders no placeholder and escapes no `$`. The
two kinds of file in *Secret-bearing files*, below, are the exception.

- Host mode withholds every top-level key name of `secrets/secrets.yml` from every layer,
  through `render_context`'s `withhold` keyword, and resolves under the strict undefined class.
  An inventory value that reads a secret is dropped with it.
- A template that reads a secret, or a value aliasing one, fails the render. The error names
  the secret key.
- A `${` in a host template is shell, and renders byte for byte.

`scripts/renderer/tests/host/test_renderer_host_mode.py` proves both halves. The secret pair goes
red when the withholding is removed, because each fixture gives the secret's name a value in a
layer.

### Secret-bearing files

Two kinds of host file hold a secret reference, and the renderer writes each reference as
`${<key>}` with cluster mode's `$$` escape (`scripts/renderer/renderer_lib/host_outputs.py`):

- **A declared output.** A spec lists the file under `outputs:`. It installs under
  `/usr/lib/homelab/secret-templates/`, and `homelab-secrets` renders it on the host.
- **A Compose file.** A file entry marked `compose: true` installs under
  `/usr/lib/homelab/compose/`, and Compose substitutes it.

Each file passes through exactly one substitution, because a second pass would read an escaped `$$`
as a reference. The package ships a symlink at the output's path. When another package owns that
path, set `link: false` and name the output in a drop-in on the consumer's unit, because `dpkg`
refuses a file over another package's file. Set `persist: true` only for a consumer that starts
before the decrypt can run. `/var/lib/homelab-secrets` then keeps the plaintext across a reboot.
