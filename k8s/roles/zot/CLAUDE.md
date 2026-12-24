# zot — the pull-through cache of ghcr.io, lscr.io and docker.io, and a writable local store

zot replaced the `registry` role's three `registry:3` processes and the `registry-gc` host
component (`docs/adr/0048-zot-replaces-the-registry-3-mirrors-and-registry-gc.md`). See
repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=zot` gates the rollout
- **Images:** `ghcr.io/project-zot/zot` (`zot_k8s_image`), `httpd` (`zot_k8s_htpasswd_image`),
  `python` (`k8s_python_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claim:** `zot-data` (no backup (StorageClass longhorn-nobackup))
<!-- /generated_from -->

## Notable

- **Both nodes pull ghcr.io, lscr.io and docker.io through it**
  (`hosts/components/k3s-server/templates/registries.yaml.j2`). containerd keeps each
  upstream as a fallback endpoint, so a down zot slows a pull but does not block it.
- **Every upstream is served under a prefix**: `ghcr/`, `lscr/` and `dockerhub/`, from
  `k8s/vars.yml:k8s_zot_upstreams`. zot ignores containerd's `ns=`
  parameter, so one zot cannot tell `linuxserver/x` on lscr.io from `linuxserver/x` on
  docker.io without a prefix. A repository outside every prefix is local only, so a push
  there never triggers a sync.
- **A GET by tag asks upstream every time; a GET by a digest zot holds does not.** A GET of a
  digest zot lacks syncs the whole image before it answers, into the store's `.sync`
  directory. The claim, not memory, bounds the largest image.
- **Retention keeps a `keep-` tag forever and counts everything else.** zot files each tag
  under the first rule whose pattern matches it, so a `keep-` tag takes no count slot. One
  count, `zot_k8s_keep_versions`, bounds the rest. An untagged manifest goes once it is outside
  that count and older than `zot_k8s_retention_delay`. A tag name goes once it is outside that
  count, whatever its age. A multi-arch version is two untagged manifests.
  `k8s/roles/zot/tests/test_zot_config.py::test_every_repository_keeps_the_held_tags_and_the_four_newest_versions`
  holds it.
  `k8s/roles/zot/defaults/main.yml:DECIDED: zot's count-based retention plus` has the ruling.
- **The pinned ClusterIP and port are global** (`k8s/vars.yml:k8s_zot_cluster_ip`,
  `k8s/vars.yml:k8s_zot_port`), because daniel-server's `registries.yaml` names them and
  containerd resolves no cluster DNS.
- **The NetworkPolicy admits containerd's two arrival addresses, the tagger and
  source-controller.** Pulls on daniel-box come over the loopback hostPort as its cni0
  gateway. Pulls on daniel-server come over the ClusterIP as its flannel.1 address. The pod is
  in `k8s/roles/netpol-baseline/defaults/main.yml:netpol_baseline_exempt_workloads`.
- **Break-glass promotion pushes to the local `homelab-manifests` repository**
  (`k8s/roles/flux/defaults/main.yml:flux_break_glass_url`, `docs/recovery/break-glass.md`).
  source-controller reads it anonymously, under a standing grant:
  `k8s/roles/zot/builder.py:DECIDED: a standing grant for source-controller to zot`
  has why it is not applied by hand at break-glass time.
  `k8s/roles/zot/tests/test_zot_networkpolicy.py::test_source_controller_is_admitted_to_zots_port_by_one_peer`
  holds the peer's shape, and
  `k8s/roles/zot/tests/test_zot_networkpolicy.py::test_the_break_glass_repository_is_on_zot_and_outside_every_sync_prefix`
  holds the repository outside every sync prefix.
- **Anyone the NetworkPolicy admits may read; only `zot_k8s_writer_user` may write.** Its
  password is the SOPS key `zot_writer_password`, in the `zot-writer` Secret. The
  `zot-htpasswd` init container hashes it into zot's htpasswd file at pod start, so a
  rotation changes one value and rolls the pod. The tagger and a break-glass push use it.
  An anonymous read still syncs on demand.
  `k8s/roles/zot/tests/test_zot_config.py::test_anyone_may_read_and_only_the_writer_may_write`
  holds the rule.

## What the tagger writes (the autonomous-role contract)

The `zot-tagger` CronJob runs `k8s/roles/zot/files/zot_tagger.py` on
`k8s/roles/zot/defaults/main.yml:zot_k8s_tagger_schedule`, with `concurrencyPolicy: Forbid`.
It changes zot's tags with no human in the loop, so its authority is written here to keep a
later edit from widening it.

- **Scope:** it pushes `keep-<digest hex>` tags onto the manifests of every live ghcr.io,
  lscr.io and docker.io ref, and onto each index's `zot_k8s_tagger_platform` child. It deletes
  `keep-` tags whose digest no workload names. It never deletes a manifest and never touches
  a tag without the `keep-` prefix. It never reads a repository outside an upstream prefix,
  such as break-glass's.
- **Authoritative source:** the `image` and `imageID` of every pod, Deployment, StatefulSet,
  DaemonSet, CronJob and Job, read through a read-only ClusterRole
  (`k8s/roles/zot/builder.py:_tagger_rbac`). The same role lists Flux's OCIRepositories and
  Kustomizations, which say whether the cluster runs the last-good release.
  `tests/k8s/rbac/test_rbac_against_rest_script.py::test_the_zot_tagger_role_grants_every_call_its_script_makes`
  holds the grant to the calls the script makes.
- **Abort valves:** a zot that has not answered `GET /v2/` once
  `k8s/roles/zot/files/zot_tagger.py:ZOT_WAIT_SECONDS` has passed fails the run before it reads
  the cluster. An unreadable workload or Flux list fails the run before any tag changes. A run
  that finds no upstream ref deletes nothing. Nor does a run that finds a Kustomization off the
  last-good release (`k8s/roles/zot/files/zot_tagger.py:on_last_good`), so a reset finds every
  image it needs. A Kustomization that stays unready, or suspended by hand, therefore stops the
  sweep, and each run's log says `the sweep is skipped`. One that `flux_suspend` holds does not
  (`k8s/roles/zot/files/zot_tagger.py:suspended_in_git`). A repository in which any ref failed
  or waited for budget is not swept.
- **Rate:** each upstream syncs at most `zot_k8s_tagger_new_per_run` digests zot lacks per
  run, because Docker Hub's anonymous limit is shared with the nodes' own pulls.
- **Evidence:** each failure is a `failed:` line in the Job log, and the last line counts the
  run. A run with any failure exits 1. Observability's `ZotTaggerFailed` pages on the newest
  finished run failing, and `ZotTaggerStale` on no success in an hour, both in
  `k8s/roles/observability/files/rules/registry.yaml`.
- **Reverse:** a deleted `keep-` tag leaves its manifest untagged. zot removes it once it is
  outside the newest `zot_k8s_keep_versions` and the repository stored it more than
  `zot_k8s_retention_delay` ago, which for a long-held digest is at once. The next run
  re-tags anything a workload names again, and its GET syncs back a removed manifest.

## Editing

- Manifests: `k8s/roles/zot/builder.py`. Its `service.yaml` pins the ClusterIP, so the
  shared default Service does not render. No IngressRoute: an unauthenticated registry stays
  off the LAN.
- zot's config is built in `k8s/roles/zot/builder.py:zot_config` from
  `k8s/roles/zot/defaults/main.yml`: the image pin, Renovate stance, resources, uid, claim,
  upstreams, retention and the tagger's settings.
- The tagger is tested by `k8s/roles/zot/tests/test_zot_tagger.py`.
