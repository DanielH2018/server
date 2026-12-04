# zot-pilot — a side-by-side pilot of zot in place of the three registry:3 processes

The pilot for #10099. It runs zot beside the `registry` role's push store and two mirrors, and
the role is deleted once the operator rules replace or keep. See repo-root `CLAUDE.md` for
shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=zot-pilot` gates the rollout
- **Images:** `ghcr.io/project-zot/zot` (`zot_pilot_k8s_image`), `python`
  (`zot_pilot_k8s_fault_image`)
- **Route:** none (no `templates/ingressroute.yaml.j2`)
- **Claim:** `zot-pilot-data` (no backup (StorageClass longhorn-nobackup))
<!-- /generated_from -->

## Notable

- **No node pulls through it.** No `registries.yaml` names it, so a fault here reaches no
  workload. Tests reach it on daniel-box's loopback hostPort, the entry's `port`.
- **Every upstream is served under a prefix**: `ghcr/`, `lscr/`, `dockerhub/`, and one per
  fault mode (`pass/`, `cut3/`, `cut7/`, `cut7r3/`, `expire/`, `revoke/`). zot ignores
  containerd's `ns=` parameter, so one zot cannot tell `linuxserver/x` on lscr.io from
  `linuxserver/x` on docker.io without a prefix.
- **The `zot-fault` sidecar breaks transfers on purpose.** Each of its loopback ports relays
  to ghcr.io and plays one row of #10099's fault table, as
  `k8s/roles/zot-pilot/defaults/main.yml:zot_pilot_k8s_fault_modes` configures it.
  `k8s/roles/zot-pilot/files/zot_fault_proxy.py` has the modes.
- **Retention is count-based**, `zot_pilot_k8s_keep_revisions` per repository, tagged and
  untagged, on a short GC interval, so the keep-set case runs inside the pilot. A tag
  starting `keep-` is never removed. zot files each tag under the first rule whose pattern
  matches it, so a `keep-` tag takes none of the count's slots. Pushing such a tag onto a
  digest is how a keep-set tagger would protect what the cluster runs.
- **A repository outside every prefix is local only.** A push to one, as break-glass does,
  never triggers a sync.

## Editing

- Manifests: `templates/`. The Service renders from
  `k8s/templates/service-default.yaml.j2`, off the containers_list entry. No IngressRoute.
- Image pins, Renovate stance, resources, uid, upstreams and fault modes:
  `defaults/main.yml`.
