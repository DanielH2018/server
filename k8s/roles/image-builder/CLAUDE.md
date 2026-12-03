# k8s/image-builder — holds the build contexts promote's `images` job builds from

Each caller role lists its builds in an `image_builder_builds` default
(`scripts/renderer/renderer_lib/task_inputs.py:image_contexts`). This role's
`templates/context-configmap.yaml.j2` turns each build into its context: the
rendered `Dockerfile` plus the files it COPYs. The renderer writes those contexts
and their content tags, and promote's `images` job
(`scripts/deploy_tools/ci_images.py`) builds each one and pushes it to GHCR. See
repo-root `CLAUDE.md` for shared conventions.

**No standalone deploy tag.** `--tags image-builder` selects nothing: it is not a
`containers_list` entry (`k8s/services.yml`), and no render applies anything from
this role.

## At a glance

- **Callers:** `ical-proxy`, `pi-peer-backup`, `n8n`, `code-server`,
  `nut`, `homelab-mcp`, `valheim`, `karakeep`, `airflow`, `vault-mcp`
  (`scripts/renderer/renderer_lib/images.py:builder_roles`) — each lists its builds'
  `image_builder_*` vars in its own `image_builder_builds` default.
- **Renovate does not automerge here**
  (`k8s/roles/image-builder/defaults/main.yml:k8s_autodeploy`). The role pins no image
  and renders no workload, and its context template defines the images every caller
  above consumes (`scripts/renderer/renderer_lib/images.py:render_images`), so a bad
  edit here is upstream of all of them.

## Notable

- **Every build has one immutable name:** `ghcr.io/danielh2018/<name>:<content tag>`,
  where the content tag is `sha-<12 hex>` derived from the build inputs.
  - The hash is taken over `context-configmap.yaml.j2`'s own render, `data` only. That mapping
    is every byte the build reads, so no second list of inputs can fall out of step with it,
    and a comment edit in that template does not rebuild the images.
  - The renderer computes `k8s_built_image_tags` (name → tag) for the roles that deploy these
    images. **Every `*_k8s_image` pin of a built image reads it**
    (`tests/k8s/flux/test_built_images_name_the_content_tag.py` requires it).
  - `scripts/lib/render_guard.py:BUILT_IMAGE_TAG_STUBS` seeds one for every rendered-manifest
    guard, which would otherwise check `:latest` while production renders the hash.

## Flux-owned roles (target slice D5.4)

- **The renderer writes every context this role defines.** `homelab-render cluster` writes
  each of the contexts to `DIR/images/<name>/` and each content tag to
  `DIR/images/tags.json` (`scripts/renderer/renderer_lib/images.py`). The tag is
  `scripts/renderer/renderer_lib/derived.py:content_tag` over the same `data`, which equals
  this role's own expression.
- **For a flux-owned role, the content tag comes from `DIR/images/tags.json`.** The
  consumer's ref renders from the same computation, and the render refuses a ref that
  differs. `scripts/lib/render_guard.py:BUILT_IMAGE_TAG_STUBS` stays a stub for guards.
- **The promote workflow's `images` job builds every context** (D5.4a2), and `publish`
  needs it. It recomputes each context's content tag from the files under
  `DIR/images/<name>/`, refuses one that differs from `tags.json`, and pushes
  `ghcr.io/danielh2018/<name>:<content tag>` only when GHCR does not serve that tag
  (`scripts/deploy_tools/ci_images.py`). A served tag is never rebuilt, so the tag stays
  immutable. Every consumer pulls its image from GHCR.
- **A package refresh that no pin moves is a hand PR.** The PR bumps a `rebuild_stamp` data
  key in the context, which moves the content tag. No context carries that key yet.
  The plan is `docs/archive/deploy/d5-bulk-move.md`, *Images built by CI (D5.4)*.

## Editing

- Context shape: `k8s/roles/image-builder/templates/context-configmap.yaml.j2`. The
  renderer reads it for each content tag
  (`scripts/renderer/renderer_lib/images.py:render_images`).
- Not deployed standalone, and no caller reaches it: every caller is a k8s entry. promote's
  `images` job builds their images (`scripts/deploy_tools/ci_images.py`).
