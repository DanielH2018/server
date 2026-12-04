# flux — the Flux controllers and the objects they follow (k3s, daniel-box)

Flux's source-controller, kustomize-controller and notification-controller, in the
`flux-system` namespace. They follow the promoted artifact `prod`, and Flux applies this role
too, as `flux bootstrap` would arrange (D5 step 29): the `flux` Kustomization applies the
components, and `flux-deferred` applies the sync objects, the root among them. The root
applies `flux-deferred` in turn. `sops-age` stays operator-created bootstrap material. A rebuilt
cluster gets Flux from `docs/deploy/flux-deploy-plane.md`'s *Bootstrapping Flux on a rebuilt cluster*.
That page is the
operator's view; the slice plans are `docs/archive/deploy/d1-flux-installed.md`
and `d5-bulk-move.md`.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=flux` gates the rollout
- **Image:** `python` (`flux_job_image`)
- **Route:** none (no `templates/ingressroute.yaml.j2`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

## The vendored install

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
  `.github/workflows/ci.yml`'s `flux_roundtrip` and `sops_manifest_type_proof` jobs, in
  `.github/workflows/bootstrap-drill.yml` and in `.github/workflows/flux-deletion-drill.yml`.
  So the CLI that pushes and tags the artifact and the CLI that proves the round trip move
  with the controllers. Each job restores the CLI tarball from an `actions/cache` keyed on that
  pin and fetches the release only on a miss (#7778). `sops_manifest_type_proof` also applies
  this file as it stands to a kind cluster, so a regeneration re-runs D3.3d's in-cluster proof
  on the new controller images. A `# renovate:` comment above each pin is what Renovate reads,
  and `scripts/tests/test_renovate_flux_cli.py` fails a pin that lost it (#4822). For a bump by
  hand, set every pin and the homelab-tools `flux` blocks yourself.
  The `promote-flux-cli-matches-the-controllers` row of
  `tests/repo/census_rows/test_census_rows_workflows.py` fails a drift.
- **A regeneration also refreshes the CRD schemas.** The render check validates Flux objects
  against schemas taken from this file's CRDs. To move them with the controllers, run
  `uv run python scripts/validate/refresh_vendored_schemas.py` in the bump PR and review the
  diff under `scripts/validate/schemas/`.
  `scripts/validate/tests/renders/test_refresh_vendored_schemas.py::test_every_vendored_crd_schema_matches_its_manifest`
  fails until it runs.

## How the render meets the fleet guards

DECIDED: the vendored Deployments meet each fleet guard by a render-time patch, never by an
exemption row, with one exception. From the target architecture's slice D5 on, these
controllers apply every service, and an exemption would be a lasting hole for that workload.
`templates/components.yaml.j2` passes the file through the `flux_components` filter
(`scripts/renderer/template_filters/flux_components.py`), which:

- merges `flux_pod_patch` into each Deployment: `revisionHistoryLimit`, `enableServiceLinks:
  false`, and a pod-level `runAsUser`/`runAsGroup` of 65534, the uid each image declares;
- states `RollingUpdate` where upstream leaves the strategy implicit. source-controller keeps
  upstream's `Recreate`, and its row in `tests/k8s/workloads/test_deploy_strategy.py:_RECREATE`
  is the one exemption;
- sets each pod's class from `containers_list | tier_priority_class('flux')`, so the `flux`
  entry's `tier: platform` gives `homelab-critical`, below the system classes like every
  homelab tier;
- renames `data`, `tmp` and `temp` to `<deployment>-<suffix>` (`flux_volume_suffixes`), in
  `volumes` and every `volumeMounts`. A merge patch cannot rename a list item. The filter
  refuses a volume the map does not name, so a regeneration that adds one fails the render;
- sets each flag `flux_controller_args` names on its controller, replacing upstream's value
  for that flag. kustomize-controller's `--concurrent` is `k8s_rollout_batch_width` plus one,
  so Flux reconciles as many tags at once as the deploy play rolls workloads, and the
  soak holds the extra worker from the start of a rollout.
  `scripts/deploy_tools/chained_timeout.py:CONCURRENT` sizes `verify`'s queueing term from
  the width alone.

**This role reads `containers_list`.** The `tier_priority_class` call above makes it one, so
an added, removed or reordered entry reaches `flux` through the GitOps broad plane, whatever
`k8s_autodeploy` says. `docs/deploy/flux-deploy-plane.md` has what that means for a PR that changes
an entry.

## The `flux-system` fence

Upstream's `allow-egress` stays: it selects every pod in `flux-system` and admits ingress only
from pods there, so it is the namespace's default-deny, and its same-namespace rule carries
artifact fetches and controller events. `k8s/roles/flux/templates/networkpolicy.yaml.j2` adds
`flux-allow-prometheus`, which admits only the `app: prometheus` pods in `observability` to
the metrics port 8080
(`tests/k8s/workloads/test_flux_role.py::test_all_namespace_peers_is_clean_on_the_rendered_fence`).
Its egress rule is empty, which admits every destination. Egress is enforced
(`docs/adr/0009-networkpolicy-default-deny-ingress.md`), so narrowing that rule takes effect. A change that adds a Receiver adds its fence with it.

## Rollouts

**Its checks.** The `flux` Kustomization's `wait: true` health check on the three Deployments
and the soak hold the rollout.

`manifests_rollout: ''` skips the shared wait, which covers one Deployment, and
`manifests_self_rollouts` names the three controllers for the release record. Every
`flux_controllers` entry carries `restart_on: []`, because nothing in this role restarts a
controller and no controller reads a Secret or ConfigMap through its pod spec; `defaults/main.yml`
has the full reason. The release record would otherwise owe all three a restart after a
NetworkPolicy edit, or after a rotation of either Secret that `templates/secret.yaml.j2` renders or
of the SOPS manifest `templates/github-status-secret.yaml.j2`.

**HISTORY — Memory, an idle floor.** On 2026-10-13, with no source configured, `kubectl top
pod -n flux-system` read source-controller at 16Mi, kustomize-controller at 18Mi and
notification-controller at 24Mi, beside a 64Mi request each. That was the floor for a root
that applied nothing.

**HISTORY — Memory, following `prod`.** Later on 2026-10-13, three hours after the root first
followed `prod`, the working set was higher. The three controllers requested 192Mi in all,
64Mi each, and each was limited to 1Gi. The peak is the largest
`container_memory_working_set_bytes{namespace="flux-system",container="manager"}` over those
three hours:

| Controller | `kubectl top` at 03:46Z | Three-hour peak |
|---|---|---|
| kustomize-controller | 63Mi | 70.1Mi |
| source-controller | 24Mi | 29.8Mi |
| notification-controller | 27Mi | 27.8Mi |

**HISTORY —** kustomize-controller ran above its 64Mi request while it applied an empty
root. The node had room, and the 1Gi limit was about fourteen times the peak, so the request
stayed at 64Mi until a measurement under load.

**HISTORY — Memory, under full load.** On 2026-10-23 the operator deleted the
kustomize-controller pod, and its replacement reconciled about 115 Kustomizations from cold. A
promote in the same hour applied a new bundle revision to every Kustomization. Over that hour
`probe.py metric` read a peak working set of 174002176 B, about 166 MiB. The steady working set
is 145 to 155 MiB. The pod it replaced read a 24-hour peak of 176783360 B. The 63Mi to 70.1Mi
figure above was an empty root, so it understates the load by more than half.

**kustomize-controller's request covers its full-load peak.** A request of 64Mi falls short
of that peak by 2.3 times, so `flux_controller_resources` (`k8s/roles/flux/defaults/main.yml:flux_controller_resources`)
raises kustomize-controller's request to 192Mi, which covers the peak with about 15
percent headroom. The limit stays at 1Gi. source-controller and notification-controller keep
64Mi, because the full-load measurement covered only kustomize-controller.

## What Flux follows

`templates/sync.yaml.j2` renders the OCIRepository `homelab` on `prod`, the OCIRepository
`last-good`, the root Kustomization `homelab`, and the Providers and Alerts that post commit
statuses and Discord errors. `docs/deploy/flux-deploy-plane.md` describes each object.

- **It is a deferred file, applied after the CRDs.** The renderer writes it into
  `cluster/flux-deferred/`, and the Kustomization `flux-deferred` depends on `flux`, so the
  CRDs that `components.yaml` carries exist before Flux applies these objects.
- **`flux` renders `prune: false`, and `flux-deferred` renders `prune: true`.** The components
  carry Flux's own CRDs. A controller upgrade whose components drop a CRD would otherwise
  delete that CRD and every object of its kind, and `deletionPolicy: Orphan` covers only a
  delete of the Kustomization itself. The cost is traefik-crds': an object a later upgrade
  drops stays until the operator deletes it (**operator-only**).
  `scripts/renderer/tests/bundle/test_renderer_crd_census.py` names `flux` as a member. The lever
  reaches `flux` alone (`scripts/renderer/renderer_lib/bundle.py:flux_files`, its decision
  marker), so a sync object the render drops is pruned.
- **The source is pinned.**
  `scripts/renderer/tests/manifests/test_renderer_bootstrap_documents.py` fails a render whose
  OCIRepositories move off `oci://ghcr.io/danielh2018/homelab-manifests`, `prod` and
  `last-good`, or the `promote` signer, because a broken source cuts Flux off from the commit
  that would fix it.
- **The signer identity is pinned twice.** `flux_signer_subject` and `flux_signer_issuer` are
  the regular expressions the OCIRepository matches, and `scripts/deploy_tools/forge.py` holds
  the same identity for `promote.py`'s `cosign verify`.
  `tests/k8s/flux/test_flux_sync.py` fails a drift between the two.

## The suspend lever is gone

The renderer refuses `flux_sync_suspend: true` (`scripts/renderer/renderer_lib/suspension.py`),
and `sync.yaml.j2` renders no `spec.suspend`. Flux applies these objects itself, so a suspend
from the render would stop the OCIRepository that has to fetch the commit clearing it. An
explicit `false` would take the field back from a hand suspend at the next reconcile of
`flux-deferred`. To stop everything, the operator suspends the OCIRepository `homelab` by hand,
with its resume beside it: `docs/deploy/flux-deploy-plane.md`, *Recovering Flux by hand*.

## The verify drill

`flux_verify_drill: true` renders a second OCIRepository, `verify-drill`, which follows the
unsigned tag that a `verify_drill` dispatch of `promote` pushes. It must read Ready=False with
a verification error. The `deploy-errors` Alert does not name it, so it posts nothing to
Discord (`tests/k8s/flux/test_flux_sync.py::test_deploy_errors_names_no_drill_source`). The way out
is the lever set back to `false`: the render drops the document
(`tests/k8s/flux/test_flux_sync.py::test_verify_drill_renders_only_while_its_lever_is_on`), and
`flux-deferred`'s prune deletes `ocirepository/verify-drill` at its next reconcile after the
promotion.

**What the dispatch checks.** `publish` pushes with `--reproducible`, so a drill at the commit
`prod` already carries would reuse `prod`'s signed digest. The drill push therefore carries the
annotation `io.homelab.verify-drill=true`, so no signed push carries its digest, and the
dispatch fails unless `cosign verify` refuses that digest (#4826,
`tests/repo/ci_workflows/test_promote_drill_workflow.py::test_the_drill_path_holds_every_property`). The refusal alone proves
nothing, because cosign (the `COSIGN_VERSION` pin in `.github/workflows/promote.yml`) reads a registry error on its bundle probe as "no bundle"
(#4829). The dispatch therefore also reads the registry itself, and fails unless it answers
that the digest has no referrer and no legacy `.sig` tag
(`tests/repo/ci_workflows/test_promote_drill_workflow.py::test_the_refusal_step_passes_only_on_a_registry_that_holds_no_signature`). GHCR serves no referrers API, so
cosign keeps a digest's bundle in the referrers tag `sha256-<hex>`.

**HISTORY — The drill ran on 2026-10-13.** The first dispatch was a false green: `verify-drill`
read Ready=True with its signature verified (#4820), because the drill ran at the commit
`prod` already carried and its digest equalled `prod`'s signed digest. The re-dispatch
pushed `sha256:5bac820c…bb97` unsigned. At 04:45:39Z `verify-drill` read Ready=False with
"failed to verify the signature using provider 'cosign keyless': no signatures found", and
`homelab` stayed Ready. `deploy-errors` posted nothing to Discord, because it names only the
OCIRepository `homelab`. `FluxNotReady` stayed quiet for the same reason, and
`ALERTS{alertname=~"Flux.*"}` returned no data. The lever then went back to `false`.

## Tokens

- **No agent token ever carries `write:packages`.** Pushing an artifact, signing it and moving
  the `prod` tag happen only in the promote workflow's code-free jobs, under that job's
  `GITHUB_TOKEN` (`tests/repo/_promote_workflow.py:PERMISSIONS`). An agent session's token never holds the scope.
- **`PROMOTE_TOKEN` rotation (operator-only).** The promote workflow reads `DEPLOY_HOLD` and
  writes `PROD_DIGEST` with the repository secret `PROMOTE_TOKEN`, a fine-grained token with
  Variables read and write on two repositories, `DanielH2018/server` and
  `DanielH2018/dotfiles`, and a 90-day expiry. To rotate it, mint the
  replacement, set it with `gh secret set PROMOTE_TOKEN -R DanielH2018/server`, store the copy
  with `sops set` as `promote_token`, run `uv run python
  scripts/secrets_mgmt/secret_rotation.py sync`, and commit `secrets/secret_rotation.yml`.
  The copy's registry row (`secrets/secret_rotation.yml:entries.promote_token.tier`) is on the
  `external-90d` tier with `source: record`, so the audit flags it before the token expires
  (`scripts/secrets_mgmt/tests/test_secret_registry.py::test_the_live_registry_marks_exactly_the_three_record_keys`).
- **GitHub App credentials rotation (operator-only).** notification-controller posts commit
  statuses as a GitHub App, which has a rate limit of its own, so a drained operator quota
  cannot stop a `flux/*` status post (#8023). The App has Commit statuses read and write, no
  webhook, and an installation on `DanielH2018/server` and `DanielH2018/dotfiles`. The SOPS
  keys `flux_github_app_id`, `flux_github_app_installation_id` and
  `flux_github_app_private_key` hold its App ID, its Installation ID and its PEM private key.
  They live only in SOPS, with no GitHub secret beside them.
- **The App credentials reach the cluster as a SOPS manifest.** Flux deletes the newlines of a
  substituted PEM and types an all-digit ID as a number, so all three keys are
  `scripts/renderer/renderer_lib/sops_entries.py:SOPS_MANIFEST_KEYS` keys.
  `k8s/roles/flux/defaults/main.yml:render_sops_manifests` ships
  `templates/github-status-secret.yaml.j2` as its SOPS-encrypted copy, and the `flux`
  Kustomization renders `decryption` with `sops-age`. The Secret `flux-github-status` holds the
  keys `githubAppID`, `githubAppInstallationID` and `githubAppPrivateKey`, and the
  `github-status` Provider sets `address` to the repository URL and reads that Secret
  (`tests/k8s/flux/test_flux_sync.py::test_the_github_status_provider_authenticates_as_a_github_app`). To
  rotate the private key, generate a new one in the App's settings, store it with `sops set`
  as `flux_github_app_private_key`, run `uv run python
  scripts/secrets_mgmt/secret_rotation.py sync`, and write the cluster file and the SOPS
  manifest with `cluster_vars.py write`, then commit. notification-controller reads the
  Secret on each event, so no controller restarts.

## The break-glass source form

`flux_break_glass: true` renders the OCIRepository `homelab` against the in-cluster registry
instead of GHCR. It reads the registry over plain HTTP and verifies against the Secret
`flux-break-glass-key`, which holds the public half of the operator's break-glass cosign key and
nothing else. The default is `false`, and `tests/k8s/flux/test_flux_sync.py` pins the
production render. Normal operation reads the Secret nowhere, because the production source
verifies keyless against the `promote` identity. The runbook is in `docs/recovery/break-glass.md`
(*GitHub, GHCR or Sigstore is unreachable*), and operator-only to run. `flux-deletion-drill`
renders this role's templates with the lever on and a throwaway key, so a change to
`templates/sync.yaml.j2`, `templates/secret.yaml.j2` or
`templates/github-status-secret.yaml.j2` runs the drill on its PR.
