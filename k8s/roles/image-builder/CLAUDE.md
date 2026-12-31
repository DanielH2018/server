# k8s/image-builder — holds the build contexts promote's `images` job builds from

Each caller role lists its builds in an `image_builder_builds` default
(`scripts/renderer/renderer_lib/task_inputs.py:image_contexts`).
`scripts/renderer/builders/image_context.py:context_data` turns each build into its context:
the rendered `Dockerfile` plus the files it COPYs. A source in `image_builder_context_files`
may be a folder, which goes into the context whole. The renderer writes those contexts
and their content tags, and promote's `images` job
(`scripts/deploy_tools/ci_images.py`) builds each one and pushes it to GHCR. A build's
variables hold no secret key (`scripts/renderer/renderer_lib/task_inputs.py:site_variables`),
so a Dockerfile, a context template or a build var that names one fails to render. See
repo-root `CLAUDE.md` for shared conventions.

**No standalone deploy tag.** `--tags image-builder` selects nothing: it is not a
`containers_list` entry (`k8s/services.yml`), and no render applies anything from
this role.

## At a glance

- **Callers:** `ical-proxy`, `n8n`, `code-server`, `home-assistant`,
  `nut`, `homelab-mcp`, `valheim`, `karakeep`, `airflow`, `vault-mcp`,
  `sonarr`, `radarr`, `lidarr`, `qbittorrent`, `crowdsec`,
  `jupyterlab`
  (`scripts/renderer/renderer_lib/images.py:builder_roles`) — each lists its builds'
  `image_builder_*` vars in its own `image_builder_builds` default.
- **Renovate does not automerge here**
  (`k8s/roles/image-builder/defaults/main.yml:k8s_autodeploy`). The role pins no image
  and renders no workload, and its defaults sit under every build of the callers
  above (`scripts/renderer/renderer_lib/task_inputs.py:site_variables`), so a bad
  edit here is upstream of all of them.

## Notable

- **Every build has one immutable name:** `ghcr.io/danielh2018/<name>:<content tag>`,
  where the content tag is `sha-<12 hex>` derived from the build inputs.
  - The hash is taken over the files `context_data` returns. That mapping
    is every byte the build reads, so no second list of inputs can fall out of step with it.
  - The renderer computes `k8s_built_image_tags` (name → tag) for the roles that deploy these
    images. **`scripts/renderer/builders/workload.py:built_image` puts it in every built image's ref**
    (`tests/k8s/flux/test_built_images_name_the_content_tag.py` requires it).
- **A role runs another role's image by naming that role in `image_builder_uses`** in its own
  `defaults/main.yml` (`scripts/renderer/renderer_lib/task_inputs.py:used_builders`), as
  `traefik` and `authelia` name `crowdsec`. `built_image` then returns that image's ref too.

## Flux-owned roles

- **The renderer writes every context this role defines.** `homelab-render cluster` writes
  each of the contexts to `DIR/images/<name>/` and each content tag to
  `DIR/images/tags.json` (`scripts/renderer/renderer_lib/images.py`). The tag is
  `scripts/renderer/renderer_lib/derived.py:content_tag` over the same files.
- **For a flux-owned role, the content tag comes from `DIR/images/tags.json`.** The
  consumer's ref renders from the same computation, and the render refuses a ref that
  differs.
- **A promotion with no new image skips the `images` job.** When the newest signed bundle
  records every image and GHCR serves each digest, the `contexts` job reuses them all
  (`scripts/deploy_tools/ci_images.py:reuse`) and renders the bundle itself.
- **Otherwise the promote workflow's `images` job settles every image's digest**, and `render`
  needs it. It recomputes each context's content tag from the files under
  `DIR/images/<name>/`, and refuses one that differs from `tags.json`. It reuses the
  digest the newest signed bundle records for that image
  (`scripts/deploy_tools/promote_lib/known_digests.py:known_digests`), and builds and pushes
  every other image at the digest its build names (`scripts/deploy_tools/ci_images.py:push`).
- **Every published ref is `ghcr.io/danielh2018/<name>:<content tag>@<digest>`.** The bundle
  records the digests in `images/digests.json`, and the render refuses a ref without one
  (`scripts/renderer/renderer_lib/images.py:check_images`).
- **A second run waits for the first one's record.** When the newest bundle lacks an image and
  an earlier commit's bundle is not published, `known-digests` reads again for up to 5 minutes
  (`scripts/deploy_tools/promote_lib/known_digests.py:known_digests`). A dispatched run counts
  its own commit as such an earlier one. A first run that publishes later than that builds the
  context a second time, and the workload rolls once more onto the second build.
- **Every built image's GHCR package is public** (operator ruling 2026-10-16), because no workload
  carries a pull secret. After the `images` job first pushes a new name, the operator sets that
  package public (**operator-only**).
- **A pull request builds each context whose tag it moves, unpushed.** The last step of CI's
  `flux_roundtrip` job runs `ci_images.py build` over the same render and the base commit's.
  It builds only a tag the base does not render. A context that cannot build, such as a
  broken Dockerfile or an unpullable base digest, fails the pull request instead of the
  `images` job, whose failure would stop every promotion. A tag master already renders is
  never built here, so a broken context on master leaves other pull requests green.
- **A package refresh that no pin moves is a hand PR.** The PR bumps a `rebuild_stamp` data
  key in the context, which moves the content tag. No context carries that key.

## Editing

- Context shape: `scripts/renderer/builders/image_context.py:context_data`. The
  renderer calls it for each content tag
  (`scripts/renderer/renderer_lib/images.py:render_images`). The role has no template.
- Not deployed standalone, and no caller reaches it: every caller is a k8s entry. promote's
  `images` job builds their images (`scripts/deploy_tools/ci_images.py`).
