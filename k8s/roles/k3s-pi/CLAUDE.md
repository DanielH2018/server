# k3s-pi — daniel-pi5's k3s upgrade, which nothing waits for

One Plan, `k3s-pi`, in the `system-upgrade` namespace. The controller of the `system-upgrade`
role runs its Job on daniel-pi5. The runbook is `docs/recovery/upgrades/k3s-upgrade.md`,
*daniel-pi5 upgrades last*.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=k3s-pi` gates the rollout
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Nothing waits for the Job.** The Plan is a tag of its own because `flux_health_check_exprs`
  judges every Plan of a tag. Never add that key here, and never add daniel-pi5 to
  `system_upgrade_nodes`: each listed node gates promotion.
  `k8s/roles/k3s-pi/tests/test_k3s_pi_upgrade.py::test_no_kustomization_judges_the_pis_job`
  holds both.
- **The pin is `system-upgrade`'s.** The builder reads `k3s_version`, `k3s_binary_sha256_arm64` and
  `system_upgrade_nodes` from that role's defaults. An empty node list pauses this Plan too.
- **`depends_on: [system-upgrade]` puts it last.** Flux applies the Plan once the other two are
  Complete, so the Job never starts before daniel-box runs the version.
- **The Job's checks wait rather than fail**, because SUC does not run a failed Job again. The Job
  has no deadline for the same reason, which needs the controller's maximum to stay `0`
  (`k8s/roles/system-upgrade/files/patches/system-upgrade-controller-env.yaml`).
- **The script checks the new binary before the install**, against `k3s_binary_sha256_arm64`. The
  other nodes are checked after it, by a verify Job that Flux waits for.

## Autonomous-role contract

- **Scope.** The Job replaces the k3s binary on daniel-pi5 with the pinned version, and never
  drains, cordons or downgrades.
- **Mode and arming.** Merging the k3s pin starts it. An empty `system_upgrade_nodes` or the label
  `homelab/k3s-upgrade-paused` on daniel-pi5 pauses it.
- **Alerts.** `K3sUpgradeJobFailed` and `K3sNodeVersionSkew` in
  `k8s/roles/observability/files/rules/k3s-upgrade.yaml` have a warning rule each for daniel-pi5.
