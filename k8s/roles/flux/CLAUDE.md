# flux — the Flux controllers and the objects they follow (k3s, daniel-box)

Flux's source-controller, kustomize-controller and notification-controller, in the
`flux-system` namespace. They follow the promoted artifact `prod`, and Flux applies this role
too, as `flux bootstrap` would arrange: the `flux` Kustomization applies the
components, and `flux-deferred` applies the sync objects, the root among them. The root
applies `flux-deferred` in turn. `sops-age` stays operator-created bootstrap material. A rebuilt
cluster gets Flux from `docs/deploy/flux-deploy-plane.md`'s *Bootstrapping Flux on a rebuilt cluster*,
which is the operator's view.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=flux` gates the rollout
- **Image:** `gcr.io/go-containerregistry/crane` (`flux_drill_crane_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

## `flux` renders `prune: false` and `flux-deferred` renders `prune: true`, so a dropped CRD stays until the operator deletes it

- **`flux` renders `prune: false`, and `flux-deferred` renders `prune: true`.** The components
  carry Flux's own CRDs. A controller upgrade whose components drop a CRD would otherwise
  delete that CRD and every object of its kind, and `deletionPolicy: Orphan` covers only a
  delete of the Kustomization itself. The cost is traefik-crds': an object a later upgrade
  drops stays until the operator deletes it (**operator-only**).
  `scripts/renderer/tests/bundle/test_renderer_crd_census.py` names `flux` as a member. The lever
  reaches `flux` alone (`scripts/renderer/renderer_lib/bundle.py:flux_files`, its decision
  marker), so a sync object the render drops is pruned.

## The renderer refuses `flux_sync_suspend: true`, so the operator suspends by hand

The renderer refuses `flux_sync_suspend: true` (`scripts/renderer/renderer_lib/suspension.py`),
and the builder's `sync.yaml` holds no `spec.suspend`. Flux applies these objects itself, so a suspend
from the render would stop the OCIRepository that has to fetch the commit clearing it. An
explicit `false` would take the field back from a hand suspend at the next reconcile of
`flux-deferred`. To stop everything, the operator suspends the OCIRepository `homelab` by hand,
with its resume beside it: `docs/deploy/flux-deploy-plane.md`, *Recovering Flux by hand*.

## No agent token ever carries `write:packages`

- **No agent token ever carries `write:packages`.** Pushing an artifact, signing it and moving
  the `prod` tag happen only in the promote workflow's code-free jobs, under that job's
  `GITHUB_TOKEN` (`tests/repo/_promote_workflow.py:PERMISSIONS`). An agent session's token never holds the scope.

## `files/gotk-components.yaml` is generated, never hand-edited: regenerate it to bump Flux

`files/gotk-components.yaml` is the output of the pipeline on its first line: `flux install
--export` for the three controllers, a gawk filter that drops three documents, and a perl
step that pins each controller image by digest with `crane digest`. Nothing edits it by hand,
so a regeneration diffs as the pipeline plus upstream's change.

- **The filter drops three documents by name.** The `critical-pods-flux-system` ResourceQuota
  exists only so that `system-cluster-critical` pods admit outside `kube-system`, and no pod
  here runs at that class. It is dropped by name because the quota guard greps the tree for
  the kind, header line included. The NetworkPolicies `allow-scraping` and `allow-webhooks` admit every namespace (see
  *The `flux-system` fence*).
- **The images are pinned by digest**, as `<repo>:<tag>@sha256:<digest>`. The tag stays for
  the reader, and the kubelet pulls the digest. The fleet digest rule reads `*_image` defaults
  only, so `tests/k8s/workloads/test_flux_role.py` checks the rendered images instead.
- **To bump Flux**, set `flux_version`, then rerun line 1's pipeline at the new `--version`
  with that release's `flux` and crane v0.22.1 on `PATH`. Put the two header lines back above
  the output with the new version, and review the diff as upstream's change plus three digests.
  A release that changes `flux-view-flux-system`'s groups or verbs, or adds an aggregating
  ClusterRole, also fails `tests/k8s/rbac/test_aggregated_clusterroles.py`. Regenerating
  does not clear that failure: it widens `view` for every identity bound to it, so extend
  that module's lists only as a decision the PR states.
  Renovate cannot regenerate the file, so its PR is manual (`renovate.json`'s `fluxcd/flux2`
  rule) and the header test fails until the file is regenerated. The same PR moves the
  `FLUX_VERSION` and `FLUX_SHA256` env pin in `.github/workflows/promote.yml`, in
  `.github/workflows/ci.yml`'s `flux_roundtrip` and `sops_manifest_type_proof` jobs, and in
  `.github/workflows/flux-deletion-drill.yml`.
  So the CLI that pushes and tags the artifact and the CLI that proves the round trip move
  with the controllers. Each job restores the CLI tarball from an `actions/cache` keyed on that
  pin and fetches the release only on a miss. `sops_manifest_type_proof` also applies
  this file as it stands to a kind cluster, so a regeneration re-runs the in-cluster proof
  on the controller images. A `# renovate:` comment above each pin is what Renovate reads,
  and `scripts/tests/test_renovate_flux_cli.py` fails a pin that lost it or drifted from
  `flux_version`. For a bump by hand, set every pin and the homelab-tools `flux` blocks yourself.
- **The render check validates Flux objects against this file's CRDs**
  (`scripts/validate/validate_lib/k8s_schema.py:crd_schema_error`), so a regeneration moves the
  check with the controllers.

## How the render meets the fleet guards

DECIDED: the vendored Deployments meet each fleet guard by a render-time patch, never by an
exemption row, with one exception. These
controllers apply every service, and an exemption would be a lasting hole for that workload.
The role's builder passes the file through `flux_components`
(`scripts/renderer/template_filters/flux_components.py:flux_components`), which:

- merges `flux_pod_patch` into each Deployment: `revisionHistoryLimit`, `enableServiceLinks:
  false`, and a pod-level `runAsUser`/`runAsGroup` of 65534, the uid each image declares;
- states `RollingUpdate` where upstream leaves the strategy implicit. source-controller keeps
  upstream's `Recreate`, and its row in `tests/k8s/workloads/test_deploy_strategy.py:_RECREATE`
  is the one exemption;
- sets each pod's class from `containers_list | tier_priority_class('flux')`, so the `flux`
  entry's `tier: platform` gives `homelab-critical`, below the system classes like every
  homelab tier;
- renames `data`, `tmp` and `temp` to `<deployment>-<suffix>` (`flux_volume_suffixes`), in
  `volumes` and every `volumeMounts`. A merge patch cannot rename a list item. The function
  refuses a volume the map does not name, so a regeneration that adds one fails the render;
- sets each flag `flux_controller_args` names on its controller, replacing upstream's value
  for that flag. kustomize-controller's `--concurrent` is `k8s_rollout_batch_width` plus one,
  so Flux reconciles as many tags at once as the deploy play rolls workloads, and the
  soak holds the extra worker from the start of a rollout.
  `scripts/deploy_tools/chained_timeout.py:CONCURRENT` sizes `verify`'s queueing term from
  the width alone. Its `--requeue-dependency` equals
  `scripts/deploy_tools/chained_timeout.py:REQUEUE_DEPENDENCY_S`, so move the two together;
- drops from each ClusterRoleBinding the accounts of controllers this cluster does not run, and
  notification-controller, whose Role in `flux-system` is
  `k8s/roles/flux/builder.py:notification_rbac`
  (`tests/k8s/workloads/test_flux_role.py::test_the_notification_controller_holds_rights_in_its_own_namespace_alone`).
  An Alert, a Provider or a Receiver therefore goes in `flux-system`. A missing right shows as missing
  `flux/*` statuses, which holds every landing, so CI's `sops-manifest-type-proof` job applies the
  rendered install to a kind cluster and waits for an event;
- mounts a memory-backed emptyDir at a controller's `TUF_ROOT`, which upstream sets to
  `/tmp/.sigstore` on source-controller. Sigstore's TUF cache lives there. On the disk-backed
  `tmp` emptyDir, a file truncated by an unclean reboot survived the container's restart, and
  every OCIRepository failed verification until the operator deleted the pod. A tmpfs is
  empty after any reboot
  (`tests/k8s/workloads/test_flux_role.py::test_source_controllers_tuf_cache_is_memory_backed`).
  The weekly reboot never hit this, because kubelet's graceful shutdown replaces the pod.
  The tmpfs belongs to the pod, so a container restart with the node up, such as an OOM kill,
  keeps it. sigstore-go writes each TUF metadata file to a temp file and renames it, so a
  process crash leaves no truncated metadata. Keyless verification also runs the legacy
  sigstore/sigstore TUF client, which writes its target files in place and does not refetch
  a damaged one. The function therefore also sets `SIGSTORE_NO_CACHE=true`, which keeps that
  client's cache in process memory
  (`tests/k8s/workloads/test_flux_role.py::test_source_controllers_legacy_tuf_client_caches_nothing_on_disk`).
  sigstore-go does not read the variable. Both clients already fetch from the TUF CDN at each
  process start, so the variable adds no new network dependency.

**This role reads `containers_list`.** The `tier_priority_class` call above makes it one, so
an added, removed or reordered entry reaches `flux` through the GitOps broad plane, whatever
`k8s_autodeploy` says. `docs/deploy/flux-deploy-plane.md` has what that means for a PR that changes
an entry.

## The `flux-system` fence

Upstream's `allow-egress` stays: it selects every pod in `flux-system` and admits ingress only
from pods there, so it is the namespace's default-deny, and its same-namespace rule carries
artifact fetches and controller events. `k8s/roles/flux/builder.py:prometheus_fence` adds
`flux-allow-prometheus`, which admits only the `app: prometheus` pods in `observability` to
the metrics port 8080
(`tests/k8s/workloads/test_flux_role.py::test_all_namespace_peers_is_clean_on_the_rendered_fence`).
Its egress rule is empty, which admits every destination. Egress is enforced
(`docs/adr/0009-networkpolicy-default-deny-ingress.md`), so narrowing that rule takes effect. A change that adds a Receiver adds its fence with it.

## Rollouts

**Its checks.** The `flux` Kustomization's `wait: true` health check on the three Deployments
and the soak hold the rollout.

Nothing in this role restarts a controller. No controller reads a Secret or ConfigMap through
its pod spec, so the renderer stamps no restart annotation on the three. A NetworkPolicy edit,
or a rotation of either Secret in the builder's `secret.yaml` or of the Secret
`flux-github-status`, therefore rolls nothing.

**Each controller's memory request covers its peak working set.** `flux_controller_resources`
(`k8s/roles/flux/defaults/main.yml:flux_controller_resources`) raises upstream's 64Mi, and the
memory limit stays at 1Gi. The kubelet ranks pods for eviction by working set over request.
*Flux controller memory, measured* in `docs/deploy/flux-deploy-plane.md` has the peaks the
requests are sized to.

**kustomize-controller's CPU limit goes with its short `--requeue-dependency`.** Each requeue
costs CPU, so `flux_controller_resources` raises its limit to 2 CPUs. Never lower the limit
without returning the flag to 30 seconds.

The idle-floor and following-`prod` measurements are in `docs/deploy/flux-deploy-plane.md`, *Flux controller memory, measured*.

## What Flux follows

`k8s/roles/flux/builder.py:sync` writes the OCIRepository `homelab` on `prod`, the OCIRepository
`last-good`, the root Kustomization `homelab`, and the Provider and Alert that post commit
statuses. `docs/deploy/flux-deploy-plane.md` describes each object.

- **It is a deferred file, applied after the CRDs.** The renderer writes it into
  `cluster/flux-deferred/`, and the Kustomization `flux-deferred` depends on `flux`, so the
  CRDs that `components.yaml` carries exist before Flux applies these objects.
- **The source is pinned.**
  `scripts/renderer/tests/manifests/test_renderer_bootstrap_documents.py` fails a render whose
  OCIRepositories move off `oci://ghcr.io/danielh2018/homelab-manifests`, `prod` and
  `last-good`, or the `promote` signer, because a broken source cuts Flux off from the commit
  that would fix it.
- **The signer identity is pinned twice.** `flux_signer_subject` and `flux_signer_issuer` are
  the regular expressions the OCIRepository matches, and `scripts/deploy_tools/forge.py` holds
  the same identity for `promote.py`'s `cosign verify`.
  `tests/k8s/flux/test_flux_sync.py` fails a drift between the two.

## The verify drill

`flux_verify_drill: true` renders a second OCIRepository, `verify-drill`, which follows the
unsigned tag that a `verify_drill` dispatch of `promote` pushes. It must read Ready=False with
a verification error. The way out
is the lever set back to `false`: the render drops the document
(`tests/k8s/flux/test_flux_sync.py::test_verify_drill_renders_only_while_its_lever_is_on`), and
`flux-deferred`'s prune deletes `ocirepository/verify-drill` at its next reconcile after the
promotion.

`flux-deferred` renders `wait: true`, so the check after a Flux upgrade does not use the lever.
It applies the object by hand: `docs/deploy/flux-deploy-plane.md`, *After each Flux upgrade,
run the signature drill*.

**What the dispatch checks.** `publish` pushes with `--reproducible`, so a drill at the commit
`prod` already carries would reuse `prod`'s signed digest. The drill push therefore carries the
annotation `io.homelab.verify-drill=true`, so no signed push carries its digest, and the
dispatch fails unless `cosign verify` refuses that digest
(`tests/repo/ci_workflows/test_promote_drill_workflow.py::test_the_drill_path_holds_every_property`). The refusal alone proves
nothing, because cosign (the `COSIGN_VERSION` pin in `.github/workflows/promote.yml`) reads a registry error on its bundle probe as "no bundle". The dispatch therefore also reads the registry itself, and fails unless it answers
that the digest has no referrer and no legacy `.sig` tag
(`tests/repo/ci_workflows/test_promote_drill_workflow.py::test_the_refusal_step_passes_only_on_a_registry_that_holds_no_signature`). GHCR serves no referrers API, so
cosign keeps a digest's bundle in the referrers tag `sha256-<hex>`.

The first drill's record, a false green and its re-dispatch, is in `docs/deploy/flux-deploy-plane.md`, *The first verify drill*.

## `PROMOTE_TOKEN` and the GitHub App credentials rotate operator-only, and each reaches the cluster differently

- **`PROMOTE_TOKEN` rotation (operator-only).** The promote workflow reads `DEPLOY_HOLD` and
  writes `PROD_DIGEST` with the repository secret `PROMOTE_TOKEN`, a fine-grained token with
  Variables read and write on two repositories, `DanielH2018/server` and
  `DanielH2018/dotfiles`, and a 90-day expiry. To rotate it, mint the
  replacement, set it with `gh secret set PROMOTE_TOKEN -R DanielH2018/server`, store the copy
  with `uv run python scripts/secrets_mgmt/secret.py set promote_token`, and commit
  `secrets/values/promote_token.sops.env`. Then run `uv run python
  scripts/secrets_mgmt/secret_rotation.py sync` and commit `secrets/secret_rotation.yml`.
  The copy's registry row (`secrets/secret_rotation.yml:entries.promote_token.tier`) is on the
  `external-90d` tier with `source: record`, so the audit flags it before the token expires
  (`scripts/secrets_mgmt/tests/test_secret_registry.py::test_the_live_registry_marks_exactly_the_two_record_keys`).
- **GitHub App credentials rotation (operator-only).** notification-controller posts commit
  statuses as a GitHub App, which has a rate limit of its own, so a drained operator quota
  cannot stop a `flux/*` status post. The App has Commit statuses read and write, no
  webhook, and an installation on `DanielH2018/server` and `DanielH2018/dotfiles`. The SOPS
  keys `flux_github_app_id`, `flux_github_app_installation_id` and
  `flux_github_app_private_key` hold its App ID, its Installation ID and its PEM private key.
  They live only in SOPS, with no GitHub secret beside them.
- **The App credentials reach the cluster without a placeholder.** Flux deletes the newlines of a
  substituted PEM and types an all-digit ID as a number, so
  `k8s/roles/flux/defaults/main.yml:render_sops_manifests` lists the builder's
  `github-status-secret.yaml`. The bundle carries each credential as an encrypted file
  (`scripts/renderer/renderer_lib/sops_entries.py:attach_secret_files`), and the `flux`
  Kustomization renders `decryption` with `sops-age`. The Secret `flux-github-status` holds the
  keys `githubAppID`, `githubAppInstallationID` and `githubAppPrivateKey`, and the
  `github-status` Provider sets `address` to the repository URL and reads that Secret
  (`tests/k8s/flux/test_flux_sync.py::test_the_github_status_provider_authenticates_as_a_github_app`). To
  rotate the private key, generate a new one in the App's settings and give the downloaded file
  to `uv run python scripts/secrets_mgmt/secret.py set flux_github_app_private_key` on its
  stdin. Commit the changed file, run `uv run python scripts/secrets_mgmt/secret_rotation.py
  sync`, and commit the registry. notification-controller reads the
  Secret on each event, so no controller restarts.

## The break-glass source form

`flux_break_glass: true` renders the OCIRepository `homelab` against zot's local
`homelab-manifests` repository instead of GHCR. It reads zot anonymously over plain HTTP, so it
names no pull credential, and verifies against the Secret
`flux-break-glass-key`, which holds the public half of the operator's break-glass cosign key and
nothing else. The default is `false`, and
`scripts/renderer/tests/manifests/test_renderer_bootstrap_documents.py::test_sync_pin_problems_is_clean_on_the_render`
pins the production render. Normal operation reads the Secret nowhere, because the production source
verifies keyless against the `promote` identity. The runbook is in `docs/recovery/break-glass.md`
(*GitHub, GHCR or Sigstore is unreachable*), and operator-only to run. `flux-deletion-drill`
renders this role with the lever on and a throwaway key, so a change to
`k8s/roles/flux/builder.py` runs the drill on its PR.
