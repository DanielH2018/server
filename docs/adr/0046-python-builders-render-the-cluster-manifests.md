---
id: "0046"
title: Python Builds the Cluster Manifests
status: Accepted
date: 2026-12-03
governs:
  - "tests/repo/_manifest_template_row.py#a role's manifests come only from its builder"
  - "scripts/renderer/builders/isolation.py#the rendered result is checked, not the builder's source"
  - "scripts/renderer/renderer_lib/sops_entries.py#no check reads a template's source for the name of such a secret"
  - "scripts/renderer/renderer_lib/task_inputs.py#the secrets leave `ctx` here"
---

# Python Builds the Cluster Manifests

## Status

Accepted. Supersedes [The Renderer Keeps Jinja](0037-the-renderer-keeps-jinja-after-ansible.md).

## Context

[The Renderer Keeps Jinja](0037-the-renderer-keeps-jinja-after-ansible.md) kept Jinja for the cluster render after Ansible retired. On 2026-11-25 the operator
asked for a fresh comparison ([#10096](https://github.com/DanielH2018/server/issues/10096)),
with the conclusion of [The Renderer Keeps Jinja](0037-the-renderer-keeps-jinja-after-ansible.md) as an input and not the answer. Three options were prototyped on
karma, sonarr and authelia and run through the real render pipeline:

- improve the Jinja renderer in place;
- Helm, rendered by `helm template` in `promote`;
- Python builders in the cdk8s style, as plain functions that return the objects.

[The comparison](background/renderer-options-comparison.md) holds the measurements. The
builders port wrote the same objects as Jinja for all three roles, apart from three sonarr Job
names. Those names come from a hash of the rendered Deployment's text. It passed the five
secret rules and the Flux round trip unchanged. With comments stripped, it is 28% smaller than
the Jinja it replaces, and its pilot adds more code than it deletes. Helm needs a Python pre-pass
for about 12 values, a Go helper to replace rule 5, and a subprocess that the determinism audit
refuses. Improving in place keeps the Jinja text manifests, with rule 5's full syntax-tree proof
and indentation as a class of bug.

The session recommended improving in place, on the cost of migrating 79 role directories. Asked
which end state is better with the migration cost set aside, the comparison favoured builders.
The operator ruled on 2026-12-03 for a builders milestone.

## Decision

A Python builder renders each role's cluster manifests: Deployments, Services, routes,
NetworkPolicies, claims, Secrets and Jobs. Jinja stays for text payloads, such as config files
and scripts embedded in a ConfigMap or Secret, and for the host packages. A secret reaches a
builder as a `SecretRef`, which allows interpolation and refuses every transform.
`render_tag` stays the seam, so everything after it runs unchanged: the restart stamp, the
prune label, placeholder mode, the five secret rules, the bundle, the round trip and the
render-diff gates.

The milestone
[*Python builders for the cluster render*](https://github.com/DanielH2018/server/milestone/61)
carries the work:

- [#11174](https://github.com/DanielH2018/server/issues/11174): Job names hash canonical JSON,
  not rendered text, so a role's cutover renames no Job;
- [#11179](https://github.com/DanielH2018/server/issues/11179): the builder path in
  `render_tag`, with karma;
- [#11180](https://github.com/DanielH2018/server/issues/11180) and
  [#11181](https://github.com/DanielH2018/server/issues/11181): sonarr, then authelia;
- [#11182](https://github.com/DanielH2018/server/issues/11182) to
  [#11186](https://github.com/DanielH2018/server/issues/11186): the other roles, in five waves;
- [#11187](https://github.com/DanielH2018/server/issues/11187): the manifest template path is
  retired, with a census row that refuses a new manifest template;
- [#11188](https://github.com/DanielH2018/server/issues/11188): rule 5's scan of the payload
  templates is deleted, and no template changes.

[`python-builders.retirements.yml`](background/python-builders.retirements.yml) lists the
names the migration retires. #11188's PR marks it landed, and from then on a test fails while
any of those names is still referenced.

A role moves only when its render matches the Jinja render after YAML normalisation, in stub
and placeholder mode.

## Consequences

- Each role's cutover moves its raw-byte digest (`snapshot.role_digest8`, `digests.json`) once,
  so Flux runs that role's snapshot and soak again. The restart stamp hashes canonical JSON, so
  a matching cutover restarts no pod.
- The render-diff gate's arm 5 refuses the cutover of a suspended role. That role moves in the
  PR that resumes it, or after.
- The renderer carries one manifest path. Every shared shape lives in the builder library, and
  `k8s/templates/` holds only the Dockerfile fragments that more than one role's image includes.
- Rendered manifests lose their `#` comments. A `DECIDED:` marker in a manifest template moves
  into the builder source beside the field it governs.
- A builder is code the render runs, so each call runs it twice in forked child processes
  that hand their documents back as JSON
  (`scripts/renderer/builders/isolation.py:run_builder`). No patch a builder makes reaches
  another role or the process that writes the text. The operator ruled for this boundary on
  2026-12-12, in [#12100](https://github.com/DanielH2018/server/issues/12100), after each
  static rule against such patches was met by another route.
- A builder reads a token for each secret and never its value. The two builds give each
  secret another token: build A gives it 24 lowercase letters, and build B gives it 70
  characters that hold a double quote, a backslash, a single quote and a space. The parent
  puts each value back in place of each whole token, and it refuses the role when the two
  results differ. In what ships, each secret appears whole or not at all, and nothing else
  depends on its value or length. A secret that passes through an escaping step, or a slice
  of one shorter than 70 characters, is no whole token in build B. The operator ruled on
  2026-12-16 that the rendered result is checked, not the builder's source, and on
  2026-12-17 that the static check of the source goes. The ruling accepts four losses: a
  secret replaced by a constant; code no render reaches; a builder that walks the stack or
  the heap to its parent's memory, which holds a sentinel or a stub and never a real
  secret; and a tiny answer derived from a token, such as one bit of its hash or which of
  two secrets sorts first. The static check and its helper modules are deleted. A library
  module under `scripts/renderer/builders/` has no check of its own, and the render covers
  it through each role that calls it.
- Type mistakes replace indentation mistakes. A builder writes `int` and `str` explicitly, and a
  reviewer reads the builder library to see a field's name.
- Rule 5's scan of the payload templates is deleted, and the 15 templates that name a secret
  stay as they are. Each renders through `payload()` in its builder's child, so one that
  transforms a secret already fails the two-build comparison. The operator ruled on
  2026-12-17, in [#11188](https://github.com/DanielH2018/server/issues/11188), for this
  option over rewriting the 15 templates. The ruling keeps rule 5's vars-file clause
  (`scripts/renderer/renderer_lib/var_aliases.py:vars_file_refusals`), because the parent
  evaluates a role's defaults with the mode's secret values, and the comparison holds only
  while no default carries one. A build's Dockerfile and context templates render in the
  parent, so `task_inputs.site_variables` leaves every secret key out of their variables.
  `sops-manifest-entries` loses its third clause, because rule 4 refuses a payload template
  that names a secret the bundle ships whole, in any render that reaches it. The four accepted
  losses above cover the rest. A transform that leaves a token unchanged, such as `trim` or
  `indent` on a single-line key, ships the secret whole and without the transform.
- The [Limited Jinja for Templates](0028-the-renderer-supports-a-closed-jinja-subset.md) record's closed Jinja subset narrows to payload templates and host packages.
- Reversing this means porting the builders back to templates behind the same normalised-render
  check.

## Amendment 2026-12-21: a builder names the images its role builds

The operator ruled on 2026-12-21, in
[#12772](https://github.com/DanielH2018/server/issues/12772), that role defaults stay Jinja
resolved late, with one exception. The references to built images move into the builders,
because they were the only defaults that read a derived fact. They made the renderer resolve
every role's context twice, which took 8.4 s of a full render.
`scripts/renderer/builders/workload.py:built_image` returns the reference.

Two options lost. Making every default a literal would rewrite 252 expressions in 57 roles, and
164 of them only repeat another default of the same role. Leaving everything as it was kept the
second pass.

## Governs

The marker in `scripts/renderer/renderer_lib/cluster.py:role_context` anchors the rule that no role default reads a derived fact.

The marker in `scripts/renderer/builders/isolation.py` anchors the rule that a builder's result is checked.
`tests/repo/_manifest_template_row.py:NO_ROLE_SHIPS_A_MANIFEST_TEMPLATE` carries the marker for the rest.
The marker in `scripts/renderer/renderer_lib/task_inputs.py:site_variables` anchors the rule that a build's variables hold no secret.
The census row refuses a YAML template under a role's `templates/` outside `templates/config/`,
and `scripts/renderer/renderer_lib/cluster.py:render_tag` reads no template for a manifest.
