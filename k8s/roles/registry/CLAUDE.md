# registry — in-cluster Docker image cache

A local `registry` (`registry_k8s_image`), the push store, that holds the images an
in-cluster build Job pushed before promote's `images` job
(`scripts/deploy_tools/ci_images.py`) took the builds to GHCR. Every consumer pulls from GHCR
(`scripts/renderer/renderer_lib/images.py:ghcr_text`), so the store serves only
the verify Job's seed (`k8s/roles/registry/files/registry_verify.py:seed`), and break-glass
pushes its artifact there (`docs/recovery/break-glass.md`). It also holds the old images
of n8n, homelab-mcp, ical-proxy, nut, pi-peer-backup, code-server, terraria, valheim and
karakeep, which no consumer pulls. See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=registry` gates the rollout
- **Images:** `registry` (`registry_k8s_image`), `python` (`registry_k8s_ghcr_resume_image`),
  `gcr.io/go-containerregistry/crane` (`registry_k8s_crane_image`), `alpine`
  (`registry_k8s_netpol_probe_image`)
- **Route:** none (no `templates/ingressroute.yaml.j2`)
- **Claims:** `registry-data` (no backup (StorageClass longhorn-nobackup)),
  `registry-dockerhub-mirror` (no backup (StorageClass longhorn-nobackup)),
  `registry-ghcr-mirror` (no backup (StorageClass longhorn-nobackup))
<!-- /generated_from -->

## Nothing but `registry-gc.sh` writes a mirror's `spec.replicas`, and no manifest renders one

- The ghcr-mirror renders no `replicas:`. The GC scales it to zero, and a rendered field would give the
  apply, and later Flux, a claim on it that restores the pod mid-GC.
- **Nothing but `registry-gc.sh` writes the mirror's `spec.replicas`**, an exception the
  operator accepted to single-owner field ownership (#5732). The exception covers the
  dockerhub-mirror's `spec.replicas` too (#6536). The script is a host script in the
  `registry-gc` host component.
- **No deploy restores the mirror.** Flux renders no `replicas:` for the mirror, so a mirror
  a stopped GC left at zero stays there until the next GC run restores it.
- **A run killed mid-phase is repaired by the next one.** The stamp
  `/var/lib/registry-gc/ghcr-mirror-down` exists from before the scale-down until the mirror
  serves again, and a run that finds it restores the mirror first. Observability's
  `GhcrMirrorScaledToZero` (`files/rules/registry.yaml` there) pages one left at zero for 2h.

## The GC never collects the push store, because Flux would restore `deploy/registry` mid-GC

- **The push store is not collected.** A GC would scale `deploy/registry`, whose
  `replicas: 1` Flux renders, so Flux would restore the pod mid-GC, the corruption the
  stop-the-world rule exists to prevent. Every
  `k8s/image-builder` caller is flux-owned and pulls from GHCR, so no build reaches the store.
  It still grows. The verify Job's seed adds each new `flux_job_image` pin under a new tag. Each upstream rebuild of
  `registry_k8s_probe_source` adds a copy too. Nothing reclaims either, because only
  `garbage-collect` frees blobs.
  - **The `PVCFull` rule's page is the bound** (#5752). It pages when a claim passes
    85%, and `registry-data` is not in its `persistentvolumeclaim!~` exclusion. At about 1 GiB a year of pins,
    it pages years before the claim fills.
    `tests/services/alert_rules/test_storage_rule_literals.py::test_no_uncollected_claim_is_excluded_from_the_fullness_page`
    fails if the claim joins the exclusion. When it pages, `docs/services/registry-push-store-gc.md` is
    the procedure. The operator untags what nothing runs while the registry serves, then
    suspends the `registry` Kustomization before scaling `deploy/registry` to zero, so Flux
    cannot restore the pod mid-GC. A plain `garbage-collect` Job runs, and the resume scales
    the registry back up. `docs/services/registry-push-store-gc.md`, *Measurements behind the registry role*, holds the sizes measured in October 2026.

## No `REGISTRY_AUTH`: network reachability to `k8s_registry_port` is the access control, and `registry-data` is `longhorn-nobackup`

- **No `REGISTRY_AUTH`.** Network reachability to `k8s_registry_port` IS the access
  control. `templates/networkpolicy.yaml.j2` admits three sources. This role's self-test Jobs
  push. Each node's `cni0`/`flannel.1` gateway address carries
  containerd's pulls, which arrive SNAT'd to it, so only an `ipBlock` can admit them.
  `flux-system`'s source-controller fetches the break-glass artifact (#6046).
  `k8s/roles/registry/templates/networkpolicy.yaml.j2:DECIDED: a standing grant for source-controller`
  has why that grant stands rather than being applied by hand at break-glass time.
- **`registry-data` is `longhorn-nobackup`**, 10Gi. Every stored image rebuilds from a
  Dockerfile in this repo, so backing it up would spend B2 transactions on bytes a rebuild
  regenerates.

## The `ghcr-mirror` is its own Deployment behind the one Service that routes each port by named targetPort

- **The role runs a second registry, `ghcr-mirror`, as a pull-through mirror of `ghcr.io`**
  (ruled 2026-10-16). daniel-box's `registries.yaml` names it as the `ghcr.io` mirror
  (`hosts/components/k3s-server/templates/registries.yaml.j2`), so the node keeps a LAN copy
  of each flux-owned GHCR image it pulled and nut can cold-start during a WAN outage.
  daniel-server pulls through zot instead
  (`hosts/components/k3s-agent/templates/registries.yaml.j2`, `k8s/roles/zot/`), and
  daniel-box follows before this role's mirrors are deleted.
- It is its own Deployment, `templates/ghcr-mirror.yaml.j2`, not `REGISTRY_PROXY_*` on the
  push store and not a container in the push store's pod (operator ruling on #5680,
  2026-10-18). A registry in proxy mode refuses every manifest Put and Delete, and a sidecar
  could only be collected by scaling `deploy/registry`.
  `k8s/roles/registry/templates/ghcr-mirror.yaml.j2:DECIDED: its own Deployment` has
  the trade-off.
- It keeps the address every consumer names: `k8s_registry_ghcr_mirror_port` (5002) on the
  loopback hostPort of the registry node, and on the pinned ClusterIP. One Service fronts
  every Deployment and routes each port by a named targetPort that only one pod declares.
  `k8s/roles/registry/templates/service.yaml.j2:DECIDED: one Service fronting two`
  has why.
- Its own NetworkPolicy, beside its Deployment, admits that port only from the two node
  grants, and the netpol probe Job checks a pod is refused on it. The pod is in
  `netpol_baseline_exempt_workloads`; Flux applies netpol-baseline after this role.
- It caches every `ghcr.io` image in the cluster, not only `danielh2018`'s, because a
  `registries.yaml` mirror covers the whole host. Its store is therefore its own claim,
  `registry_k8s_ghcr_mirror_claim` (30Gi, `longhorn-nobackup`).

## The weekly GC is the mirrors' only reclaim, and its prune keeps manifest revisions, not tags

- The TTL is zero, so only the weekly GC reclaims the store (#5541). A proxy refuses
  manifest DELETE, so `hosts/components/registry-gc/templates/ghcr-mirror-gc-job.yaml.j2`'s Job, `registry-gc-ghcr-mirror`, edits
  the store offline. `registry-gc.sh` runs it with only `deploy/ghcr-mirror` scaled to zero.
  Its `prune` initContainer runs `hosts/components/registry-gc/files/ghcr-mirror-prune.sh`, and its
  `gc` container then runs plain `garbage-collect`.
- The prune's unit is a manifest revision, not a tag. A third-party ghcr.io image is pinned
  by digest, and the proxy caches a digest pull with no tag, so `--delete-untagged` on this
  store would delete every such image. A flux-owned built image runs by tag alone
  (`scripts/renderer/renderer_lib/images.py:ghcr_text`), so it is cached tagged. Per
  repository the prune keeps the `registry_k8s_ghcr_mirror_keep_revisions` (3) newest
  top-level revisions, the children of every kept index, every digest in the keep set, and
  the revision each `<repo>:<tag>` in the keep set points at.
- `registry-gc.sh` writes the keep set to the `registry-gc-ghcr-mirror-keep` ConfigMap
  before the mirror's scale-down. It holds every sha256 digest and every `ghcr.io` tag ref in pods,
  Deployments, StatefulSets, DaemonSets, CronJobs and Jobs across all namespaces. The tag
  refs protect a tag-pulled workload scaled to zero, which has no pod to report a digest.
  The script deletes the previous set first and the Job mounts it as optional, so a run that
  cannot read the cluster prunes nothing. Such a skip reports the run down, so a cause that
  persists cannot hide behind a green tile while the claim fills. Each pruned revision is a
  `pruned <repo>@<digest>` line in the Job log and in the `registry-gc` journal.

## The mirror reaches ghcr.io through a native sidecar that resumes a cut blob, so the mirror starts only after its port answers

- **The mirror reaches ghcr.io through a sidecar that resumes a cut blob** (#6401).
  ghcr.io's signed blob URL expires mid-transfer, on HTTP/1.1 and HTTP/2 alike, after about
  8 minutes. distribution's proxy refetches from byte 0 and never resumes, and containerd
  does not fall back on a short body (#5654). While GHCR is slow, a cold blob over about
  200 MB therefore never completes through distribution alone. The
  measured GHCR rates are in the comment above `REGISTRY_PROXY_REMOTEURL` in
  `templates/ghcr-mirror.yaml.j2`.
  - `REGISTRY_PROXY_REMOTEURL` names the `ghcr-resume` container on the pod's loopback,
    `registry_k8s_ghcr_resume_port`. It runs `files/ghcr_resume_proxy.py` from a ConfigMap
    named for its content, so a script edit rolls the mirror.
  - `ghcr-resume` is a native sidecar: an initContainer with `restartPolicy: Always` and a
    startupProbe that dials its port. distribution's `NewApp` dials the remote once at start
    and panics on a refused connection. As a peer container, `ghcr-resume` lost that race,
    so the mirror restarted on every rollout and failed `probe.py health registry` (#7792).
    The startupProbe holds the mirror's start until the port answers.
    `tests/k8s/edge/test_registry_ghcr_mirror.py::test_the_resume_sidecar_listens_before_the_mirror_starts`
    holds it.
  - The sidecar relays every request to ghcr.io, and rewrites a 401 challenge's
    `https://ghcr.io/token` realm to its own `http://127.0.0.1:<port>/token`, which it
    relays back to ghcr.io. distribution's `realmAllowed` drops a bearer realm on another
    host than `REGISTRY_PROXY_REMOTEURL`, so with ghcr.io's realm it sent every request
    without a token and cached nothing from 2026-10-29 until #6955.
  - The sidecar joins every `Accept` line into one value before it relays a request
    (`files/ghcr_resume_proxy.py:forwarded`). distribution sends one line per manifest
    type in random order, and ghcr.io answers 404 for a manifest whose type the value
    leaves out. Forwarding only the first line 404'd most index-by-digest pulls, and
    containerd fetched those from ghcr.io uncached (#11342).
  - It answers a blob GET
    itself. After a cut it asks ghcr.io for a fresh signed URL, with a fresh anonymous
    token if the old one expired, and continues with `Range: bytes=<sent>-`.
  - A resumed answer that is not a 206 starting at that offset aborts the response short,
    so distribution stores nothing rather than a spliced blob.
  - `k8s/roles/registry/tests/test_ghcr_resume_proxy.py` runs it against a fake
    ghcr.io whose signed URL cuts every transfer.

## The weekly GC warms the store afterward, and containerd falls back to `ghcr.io` while the mirror is at zero

- **`registry-gc.sh` warms the store after each weekly GC.** Once the mirror serves again,
  it GETs every linux/amd64 blob of every `ghcr.io` ref it read for the keep set, through
  the mirror. That caches images a node pulled before the mirror existed, and pulls that fell
  back to `ghcr.io` during a GC, while GHCR is at its normal rate rather than when a cold
  start needs them. A cached blob streams from the store and costs no WAN.
  `registry_gc_ghcr_mirror_warm_budget_s` (1800s) bounds the phase. A blob that fails to
  warm is named in the `registry-gc` journal and the run's message, and leaves the run up.
  `hosts/components/registry-gc/templates/registry-gc.sh.j2:DECIDED: a blob that fails to warm`
  has why.
- containerd falls back to `ghcr.io` while the GC scales the mirror to zero. No build writes
  the mirror's store, so the GC does not wait for builds.

## lscr.io pulls go through the ghcr-mirror, and the keep set strips both prefixes

- **lscr.io pulls go through the ghcr-mirror too** (#6257). lscr.io serves ghcr.io's
  `linuxserver/*` repositories with ghcr.io's token realm and the same digests, so every node's
  `registries.yaml` names the ghcr-mirror's endpoint for `lscr.io` as well. The proxy caches
  them under their ghcr.io path, so `registry-gc.sh` strips both prefixes when it builds the
  keep set and the warm list. Without that, the prune would delete a digest-pinned lscr.io
  image once its repository held more than the kept revisions.

## The `dockerhub-mirror` is a third registry with its own claim, a TTL of zero and its own GC phase

- **A third registry, `dockerhub-mirror`, is the pull-through mirror of `docker.io`** (#6257).
  It is `templates/dockerhub-mirror.yaml.j2`: its own Deployment, NetworkPolicy and claim
  (`registry_k8s_dockerhub_mirror_claim`, 40Gi, `longhorn-nobackup`), on
  `k8s_registry_dockerhub_mirror_port` (5005) behind the same Service. `registries.yaml` names
  it as the `docker.io` mirror. It also takes repeat pulls off Docker Hub's anonymous rate
  limit.
- It has no resume sidecar. The cut transfer that sidecar repairs is ghcr.io's signed blob
  URL expiring.
- Its TTL is zero, and the weekly GC collects it as it does the ghcr-mirror (#6536).
  distribution counts a TTL from the fetch from Docker Hub, and a pull served from the store
  never moves it, so any TTL deletes a cached image one TTL after its first fetch while a pod
  still runs it.
  `k8s/roles/registry/templates/dockerhub-mirror.yaml.j2:DECIDED: a zero TTL and the weekly GC`
  has the trade-off.
- `registry-gc.sh` collects it in a second phase, after the ghcr-mirror serves again, so
  a run takes down one mirror at a time. A dockerhub-mirror a killed run left at zero stays
  down through the next run's ghcr-mirror phase. Its own phase restores it, or the run's exit
  path does when the ghcr-mirror phase leaves its own stamp. The phase is the ghcr-mirror's with its own names: the
  `registry-gc-dockerhub-mirror` Job from
  `hosts/components/registry-gc/templates/dockerhub-mirror-gc-job.yaml.j2`, the
  `registry-gc-dockerhub-mirror-keep` ConfigMap, the stamp
  `/var/lib/registry-gc/dockerhub-mirror-down`, and
  `registry_k8s_dockerhub_mirror_keep_revisions` (3) kept per repository. Its Deployment
  renders no `replicas:` for the ghcr-mirror's reason, and observability's
  `DockerhubMirrorScaledToZero` pages one left at zero for 2h.
- The keep set and warm list read docker.io refs from every `image` and `imageID` value,
  because a docker.io ref carries no host to match. A first path component holding `.` or
  `:`, or `localhost`, names another registry. The script strips `docker.io/` and
  `index.docker.io/`, and names a one-component image such as `alpine` as `library/alpine`,
  the path containerd asks the mirror for.
- The warm reads Docker Hub only for what the store lacks, and Docker Hub's anonymous limit
  counts manifest GETs. A cold first warm may therefore be refused partway. Each refusal is a
  named failure that leaves the run up, and the store fills over the following weeks.
- node-exporter's `dockerhub-mirror-pull` sidecar proves it serves pulls, as the
  `ghcr-mirror-pull` sidecar below does for the ghcr-mirror (#6535). It GETs the exporter's
  own image by digest through port 5005, and observability's `DockerhubMirrorPullFailed` and
  `DockerhubMirrorPullNotReporting` page on it.

## A sidecar on every node proves the mirror serves pulls, because containerd falls back past a broken mirror

- **A sidecar on every node proves the mirror serves pulls** (#5542). containerd falls back
  to `ghcr.io` past a broken mirror, so nothing else notices one while the WAN is up.
  node-exporter's `ghcr-mirror-pull` sidecar
  (`k8s/roles/node-exporter/files/ghcr-mirror-pull.sh`) GETs nut's manifest every
  600s through the endpoint the node's `registries.yaml` names. The pod is hostNetwork, so
  the request reaches this role's fence from the same node grant containerd's pulls use. nut's
  role renders the tag to GET, in `k8s/roles/nut/templates/ghcr-mirror-probe-configmap.yaml.j2`.
  Observability's `GhcrMirrorPullFailed` pages a node whose check has failed for 45 minutes,
  past the longest GC hold, and `GhcrMirrorPullNotReporting` pages a node whose check file
  went stale. Both rules are in `files/rules/registry.yaml` there. The check proves the path
  and the mirror's answer, not the cache: with the WAN up, the proxy fetches a missing tag
  from GHCR and still answers 200.

## The GC run reports to the healthchecks.io dead-man and to a textfile

- The GC run reports two ways: the off-site healthchecks.io `registry-gc` dead-man and the
  `registry-gc` textfile that observability's `RegistryGcFailed` and `RegistryGcNotReporting`
  read.
  - Both rules are `warning`, the deleted tile's channel mix. Their deadline is the script's
    `DEADLINE_S`, which equals the deleted tile's interval.

## The GC job manifests stage in `/etc/rancher/k3s/manifests/registry-jobs/`, not in the role's manifest directory

- **The job manifests stage in `/etc/rancher/k3s/manifests/registry-jobs/`, not in this
  role's own manifest directory** (#1669). Their `-job.yaml` suffix keeps them out of the derived list. The two mirror GC manifests are
  the ones that mattered: `registry-gc.sh` reads them at run time, so the prune left a window in
  which GC failed on a missing manifest. daniel-box's package ships them, the script, the state
  directory and the timer from `hosts/components/registry-gc/`, because a Flux-owned role runs
  no tasks. `registry_k8s_manage_gc: false` in host_vars drops all of it from that host's next
  package version. The component keeps copies of the GC's variables in its
  `defaults/main.yml`, and
  `hosts/components/registry-gc/tests/test_registry_gc_component.py` holds them equal to this
  role's.

## Flux applies it, and the `registry-verify` Jobs run the self-tests and the netpol probe

- **Flux applies it.** `promote` publishes it. The self-tests and the netpol probe are the
  `registry-verify` Jobs in `templates/verify/`, which the renderer emits once the `registry`
  Kustomization reads Ready. `files/registry_verify.py` runs one check per Job:
  - `push` writes a fixed image through the distribution API, then seeds the pull Jobs'
    image. It copies `flux_job_image`'s linux/amd64 image into the push store under a tag
    named for the pin's digest, reading Docker Hub only when the store lacks that tag.
  - `pull`, and `pull-agent` on a cluster with an agent node, run that copy from
    `k8s_registry_pull_host`, so the pod starting is the proof (ruling on #5680). On a first
    run they wait in ImagePullBackOff until the push has seeded it. The `DECIDED:` comment
    in `templates/verify/job.yaml.j2` has the deadline arithmetic.
  - `isolation` proves all three ports refuse `app: registry-verify`.
