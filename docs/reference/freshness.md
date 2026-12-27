---
generated_from: scripts/docs/reference/freshness.py
generated_at: 2026-12-27 14:27 UTC
generated_sha: 15bf888ee
---

??? note "Generated page: how to change it"
    This page is rendered from this repository by `scripts/docs/reference/freshness.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# Doc Freshness

129 hand-written page(s). *Changed* is the page's last commit; *moved* counts the repo files the page names whose last commit is later than that. A moved source does not prove the page is wrong -- it marks the page to reread next. The generated reference pages are not listed: they are rebuilt from the tree.

| Page | Changed | Sources named | Moved since | Most recently moved |
|---|---|---|---|---|
| [Claude's Own User Account](../claude/sessions/claude-agent-user.md) | 2026-12-26 | 70 | 18 | `hosts/components/claude-code/CLAUDE.md` (2026-12-27) |
| [How Flux Deploys](../deploy/flux-deploy-plane.md) | 2026-12-26 | 95 | 15 | `k8s/roles/flux/CLAUDE.md` (2026-12-27) |
| [Host Packages](../deploy/host-packages.md) | 2026-12-26 | 61 | 14 | `docs/recovery/break-glass.md` (2026-12-27) |
| [Landing a Pull Request](../deploy/landing/landing.md) | 2026-12-26 | 59 | 13 | `scripts/deploy_tools/land_lib/detach.py` (2026-12-27) |
| [Rendering Manifests](../deploy/homelab-render.md) | 2026-12-26 | 81 | 11 | `scripts/secrets_mgmt/value_rules.py` (2026-12-27) |
| [Claude Tools in This Repo](../claude/claude-tooling.md) | 2026-12-26 | 85 | 7 | `.github/workflows/ci.yml` (2026-12-27) |
| [The Ansible Folder Is Renamed](../adr/0030-the-ansible-tree-is-renamed-for-what-it-holds.md) | 2026-12-26 | 14 | 6 | `hosts/components/renovate-agent/files/land_renovate_pr.py` (2026-12-27) |
| [Log Filtering and Redaction](../monitoring/observability/loki-homelab-pipelines.md) | 2026-12-26 | 11 | 6 | `k8s/roles/loki-homelab/CLAUDE.md` (2026-12-27) |
| [Setting Up a New Host](../recovery/host-bring-up.md) | 2026-12-26 | 21 | 6 | `README.md` (2026-12-27) |
| [Traefik Plugins and Startup](../edge/traefik-plugins-and-startup.md) | 2026-12-26 | 9 | 5 | `k8s/roles/traefik/CLAUDE.md` (2026-12-27) |
| [Automatic Fixes](../monitoring/alerting/autofix-bridge-actuators.md) | 2026-12-26 | 5 | 5 | `k8s/roles/autofix-bridge/CLAUDE.md` (2026-12-27) |
| [Restoring the k3s Control Plane](../recovery/k3s-etcd-restore.md) | 2026-12-26 | 13 | 5 | `docs/recovery/longhorn-disaster-recovery.md` (2026-12-27) |
| [Checks for Dead and Copied Code](../adr/0040-dead-names-copied-tests-and-unused-parameters-are-gated.md) | 2026-12-26 | 8 | 4 | `pyproject.toml` (2026-12-27) |
| [From Production Signals to Findings](../claude/review/production-backprop.md) | 2026-12-26 | 12 | 4 | `k8s/roles/autofix-bridge/files/autofix.py` (2026-12-27) |
| [Deploying a Change](../deploy/deploying.md) | 2026-12-26 | 21 | 4 | `.github/workflows/promote.yml` (2026-12-27) |
| [Airflow Warehouse](../services/airflow-warehouse.md) | 2026-12-26 | 7 | 4 | `k8s/roles/airflow/CLAUDE.md` (2026-12-27) |
| [Each Host Has Its Own Package](../adr/0029-each-host-is-configured-by-its-own-package-not-ansible.md) | 2026-12-26 | 9 | 3 | `hosts/lib/tests/reconcile/test_reconcile_size_census.py` (2026-12-27) |
| [Where Variables Live](../adr/background/variable-layout-migration.md) | 2026-12-26 | 12 | 3 | `k8s/vars.yml` (2026-12-27) |
| [Claiming Issues and Fan-Out](../claude/sessions/issue-claiming-and-fanout.md) | 2026-12-26 | 45 | 3 | `.github/workflows/ci.yml` (2026-12-27) |
| [External Dependencies](../edge/external-dependencies.md) | 2026-12-26 | 10 | 3 | `k8s/vars.yml` (2026-12-27) |
| [Code Scanning Is Off](../adr/0024-code-scanning-is-off.md) | 2026-12-26 | 3 | 2 | `.github/workflows/ci.yml` (2026-12-27) |
| [Pull Requests Run Only Affected Tests](../adr/0036-a-selected-run-proves-its-tree-and-a-nightly-sweep-is-the-net.md) | 2026-12-26 | 6 | 2 | `docs/deploy/ci/ci-throughput.md` (2026-12-27) |
| [How Scripts Import Each Other](../adr/0039-scripts-is-installed-in-place.md) | 2026-12-26 | 10 | 2 | `docs/repo/python-code-organization.md` (2026-12-27) |
| [Variables Live with What They Describe](../adr/0042-each-variable-lives-with-what-it-describes.md) | 2026-12-26 | 8 | 2 | `k8s/vars.yml` (2026-12-27) |
| [Docs Folders Match the Sidebar](../adr/0044-docs-pages-live-in-directories-that-mirror-the-nav.md) | 2026-12-26 | 5 | 2 | `mkdocs.yml` (2026-12-27) |
| [Services Need a Login by Default](../adr/0045-a-routed-service-is-gated-unless-it-records-why-not.md) | 2026-12-26 | 3 | 2 | `scripts/dev/new_k8s_service.py` (2026-12-27) |
| [Longhorn Backup Tiers](../adr/background/longhorn-backup-tiering.md) | 2026-12-26 | 14 | 2 | `tests/longhorn/test_every_longhorn_pvc_has_a_tier.py` (2026-12-27) |
| [Lessons from Fencing the Pods](../adr/background/networkpolicy-slice-answers.md) | 2026-12-26 | 2 | 2 | `k8s/vars.yml` (2026-12-27) |
| [Copying Claude's Memory Files](../claude/sessions/claude-memory-sync.md) | 2026-12-26 | 5 | 2 | `hosts/components/claude-code/CLAUDE.md` (2026-12-27) |
| [CrowdSec Firewall](../edge/crowdsec-waf-record.md) | 2026-12-26 | 7 | 2 | `k8s/roles/crowdsec/CLAUDE.md` (2026-12-27) |
| [Virtual Machines on daniel-server](../hosts/hypervisor-libvirt-internals.md) | 2026-12-26 | 10 | 2 | `hosts/components/hypervisor/CLAUDE.md` (2026-12-27) |
| [Uptime Robot Monitors](../monitoring/alerting/uptime-robot-monitors.md) | 2026-12-26 | 7 | 2 | `k8s/roles/monitor-bridge/tests/check_bodies/test_check_uptime_robot.py` (2026-12-27) |
| [Email to RSS](../services/email-to-rss.md) | 2026-12-26 | 3 | 2 | `.github/workflows/ci.yml` (2026-12-27) |
| [Sports Analytics](../services/sports-analytics.md) | 2026-12-26 | 9 | 2 | `k8s/roles/airflow/CLAUDE.md` (2026-12-27) |
| [Traefik as the Web Entry Point](../adr/0005-traefik-is-the-edge-with-ingressroute-crds.md) | 2026-12-26 | 2 | 1 | `scripts/renderer/template_filters/toposort.py` (2026-12-27) |
| [Longhorn for Cluster Storage](../adr/0006-longhorn-for-cluster-storage.md) | 2026-12-26 | 1 | 1 | `tests/longhorn/test_pvc_sizes_match_block_size.py` (2026-12-27) |
| [16 MiB Longhorn Blocks](../adr/0008-16-mib-longhorn-blocks.md) | 2026-12-26 | 1 | 1 | `tests/longhorn/test_pvc_sizes_match_block_size.py` (2026-12-27) |
| [Fact Checks Are a Notice on Each Change](../adr/0023-fact-support-is-a-diff-notice.md) | 2026-12-26 | 3 | 1 | `.github/workflows/ci.yml` (2026-12-27) |
| [How k3s Is Upgraded and Restarted](../adr/0025-suc-upgrades-k3s-and-homelab-k3s-restart-restarts-it.md) | 2026-12-26 | 4 | 1 | `k8s/roles/system-upgrade/CLAUDE.md` (2026-12-27) |
| [A Limited Jinja for Templates](../adr/0028-the-renderer-supports-a-closed-jinja-subset.md) | 2026-12-26 | 7 | 1 | `k8s/vars.yml` (2026-12-27) |
| [Design Checks While Writing Code](../adr/0038-design-is-checked-where-code-is-written.md) | 2026-12-26 | 5 | 1 | `pyproject.toml` (2026-12-27) |
| [Locked Backup Buckets](../adr/0041-b2-weekly-and-r2-etcd-snapshots-are-locked.md) | 2026-12-26 | 3 | 1 | `k8s/roles/monitor-bridge/tests/check_bodies/test_check_bucket_locks.py` (2026-12-27) |
| [Shell Permissions](../claude/claude-shell-permissions.md) | 2026-12-26 | 7 | 1 | `hosts/components/renovate-agent/CLAUDE.md` (2026-12-27) |
| [Checking Facts in Instruction Files](../claude/fact-status.md) | 2026-12-26 | 13 | 1 | `renovate.json` (2026-12-27) |
| [Memory Limits for Claude Sessions](../claude/sessions/claude-code-rc-caps.md) | 2026-12-26 | 13 | 1 | `hosts/components/claude-code/CLAUDE.md` (2026-12-27) |
| [Pi-hole DNS](../edge/pihole-dns-continuity-record.md) | 2026-12-26 | 4 | 1 | `k8s/roles/pihole/CLAUDE.md` (2026-12-27) |
| [Volume Snapshots and Rollback](../recovery/drills/volume-snapshot-drills.md) | 2026-12-26 | 10 | 1 | `.github/workflows/promote.yml` (2026-12-27) |
| [Configarr Anime Profile](../services/media/configarr-anime-profile.md) | 2026-12-26 | 4 | 1 | `k8s/roles/configarr/defaults/main.yml` (2026-12-27) |
| [n8n Community Packages](../services/n8n-community-packages.md) | 2026-12-26 | 3 | 1 | `k8s/roles/n8n/CLAUDE.md` (2026-12-27) |
| [This Docs Site](../adr/0001-mkdocs-site-with-generated-reference.md) | 2026-12-26 | 0 | 0 | — |
| [k3s Runs the Cluster](../adr/0002-k3s-over-docker-compose-for-the-cluster-nodes.md) | 2026-12-26 | 0 | 0 | — |
| [Secrets Encrypted in Git](../adr/0003-sops-with-age-for-secrets-at-rest.md) | 2026-12-26 | 5 | 0 | — |
| [Authelia for Every Login](../adr/0004-authelia-is-the-single-sign-on-layer.md) | 2026-12-26 | 0 | 0 | — |
| [Daily Backups to R2, Weekly to B2](../adr/0007-backup-tiering-r2-daily-b2-weekly.md) | 2026-12-26 | 3 | 0 | — |
| [Pods Refuse Traffic by Default](../adr/0009-networkpolicy-default-deny-ingress.md) | 2026-12-26 | 1 | 0 | — |
| [A Homemade Deployer over Argo CD and Flux](../adr/0010-pull-based-gitops-over-argo-and-flux.md) | 2026-12-26 | 0 | 0 | — |
| [One Lock for Every Git Tree Write](../adr/0011-one-lock-serialises-every-deploy-path.md) | 2026-12-26 | 0 | 0 | — |
| [A Deploy Waits for Healthy Pods](../adr/0012-zero-downtime-deploys-gate-on-rollout-and-restarts.md) | 2026-12-26 | 5 | 0 | — |
| [daniel-pi on Docker](../adr/0013-daniel-pi-stays-on-docker.md) | 2026-12-26 | 0 | 0 | — |
| [Longhorn Replaces Kopia for Backups](../adr/0014-kopia-retired-longhorn-owns-the-b2-credentials.md) | 2026-12-26 | 0 | 0 | — |
| [Diagrams Drawn in D2](../adr/0015-d2-for-hand-authored-diagrams.md) | 2026-12-26 | 0 | 0 | — |
| [Code Scanning on Default Setup](../adr/0016-code-scanning-stays-on-default-setup.md) | 2026-12-26 | 2 | 0 | — |
| [Separate Locks for the Tree and Each Service](../adr/0017-the-tree-lock-guards-the-tree-not-the-cluster.md) | 2026-12-26 | 0 | 0 | — |
| [Fact Checks Cover Only the Repo](../adr/0019-fact-support-stops-at-the-repo-store.md) | 2026-12-26 | 2 | 0 | — |
| [Flux Deploys the Cluster](../adr/0020-flux-applies-the-cluster-from-a-promoted-artifact.md) | 2026-12-26 | 7 | 0 | — |
| [What the Host Package Builder Trusts](../adr/0021-the-host-package-builder-trusts-master-plus-green-ci.md) | 2026-12-26 | 4 | 0 | — |
| [The Cluster Decrypts Its Own Secrets](../adr/0022-the-cluster-decrypts-its-own-file-with-its-own-key.md) | 2026-12-26 | 2 | 0 | — |
| [One Alert System](../adr/0026-one-alert-plane-on-prometheus-and-alertmanager.md) | 2026-12-26 | 3 | 0 | — |
| [Claude Batches Run on the Hosts](../adr/0027-fanout-batches-stay-on-host-cgroups.md) | 2026-12-26 | 5 | 0 | — |
| [One Check per Kind of Fact](../adr/0031-each-kind-of-fact-has-one-stateless-detector.md) | 2026-12-26 | 4 | 0 | — |
| [Game Servers Are Started from the Deploy Page](../adr/0033-game-server-replicas-are-runtime-state.md) | 2026-12-26 | 3 | 0 | — |
| [A GitHub API Budget per Session](../adr/0034-github-quota-is-budgeted-per-session-in-the-wrappers.md) | 2026-12-26 | 2 | 0 | — |
| [No Turn Limit for Two Claude Agents](../adr/0035-skeptic-and-implementer-carry-no-maxturns.md) | 2026-12-26 | 2 | 0 | — |
| [The Renderer Keeps Jinja](../adr/0037-the-renderer-keeps-jinja-after-ansible.md) | 2026-12-26 | 3 | 0 | — |
| [Claude Can Read the Obsidian Vault](../adr/0043-the-vault-is-exposed-through-an-oauth-remote-mcp-server.md) | 2026-12-26 | 2 | 0 | — |
| [Python Builds the Cluster Manifests](../adr/0046-python-builders-render-the-cluster-manifests.md) | 2026-12-26 | 2 | 0 | — |
| [Claude May Add Vault Notes](../adr/0047-the-vault-connector-may-add-notes-but-not-change-them.md) | 2026-12-26 | 1 | 0 | — |
| [zot Serves Container Images](../adr/0048-zot-replaces-the-registry-3-mirrors-and-registry-gc.md) | 2026-12-26 | 3 | 0 | — |
| [Claude May Edit and Move Vault Notes](../adr/0049-the-vault-connector-may-replace-a-section-and-move-a-note.md) | 2026-12-26 | 1 | 0 | — |
| [Only Anthropic Reaches the Vault Connector](../adr/0050-the-vault-connector-route-admits-only-anthropics-egress.md) | 2026-12-26 | 1 | 0 | — |
| [How Design Findings Are Graded](../adr/0051-a-design-finding-is-graded-by-what-leaving-it-costs.md) | 2026-12-26 | 4 | 0 | — |
| [daniel-pi Runs WireGuard Without Docker](../adr/0052-daniel-pi-runs-its-own-wireguard-and-no-docker.md) | 2026-12-26 | 1 | 0 | — |
| [Each Secret Has Its Own File](../adr/0053-each-secret-has-one-file-encrypted-to-its-readers.md) | 2026-12-26 | 3 | 0 | — |
| [Renderer Options Compared](../adr/background/renderer-options-comparison.md) | 2026-12-26 | 1 | 0 | — |
| [Claude Code Harness Articles](../claude/review/harness-articles-2026-12-09.md) | 2026-12-26 | 3 | 0 | — |
| [Opus 5.6 Article](../claude/review/opus-5-6-article-2026-12-21.md) | 2026-12-26 | 1 | 0 | — |
| [Measuring the Fan-Out Reviewer](../claude/review/reviewer-eval.md) | 2026-12-26 | 7 | 0 | — |
| [Private Access with WireGuard](../edge/wireguard-private-homelab-access.md) | 2026-12-26 | 2 | 0 | — |
| [How the Lab Fits Together](../how-the-lab-fits-together.md) | 2026-12-26 | 0 | 0 | — |
| [Homelab Docs](../index.md) | 2026-12-26 | 3 | 0 | — |
| [Volume Revert Timing](../recovery/drills/volume-revert-drill-and-sizing.md) | 2026-12-26 | 3 | 0 | — |
| [A Lost Phone or Computer](../recovery/lost-device.md) | 2026-12-26 | 0 | 0 | — |
| [Moving a Password Vault](../recovery/vaultwarden-move.md) | 2026-12-26 | 1 | 0 | — |
| [Valheim Mods](../services/games/valheim-modding.md) | 2026-12-26 | 2 | 0 | — |
| [Jellyfin Plugins](../services/media/jellyfin-plugins.md) | 2026-12-26 | 5 | 0 | — |
| [Prowlarr and FlareSolverr](../services/media/prowlarr-deploy-and-sizing.md) | 2026-12-26 | 5 | 0 | — |
| [CI Only on GitHub's Runners](../adr/0018-the-repository-stays-public-and-ci-stays-hosted.md) | 2026-12-27 | 1 | 0 | — |
| [Heavy CI Jobs May Run in the Cluster](../adr/0032-cis-heavy-jobs-may-run-on-runner-pods.md) | 2026-12-27 | 0 | 0 | — |
| [No Self-Hosted CI Runner](../adr/0054-ci-gets-no-self-hosted-runner.md) | 2026-12-27 | 2 | 0 | — |
| [Network Rules Between Pods](../adr/background/networkpolicy-default-deny.md) | 2026-12-27 | 6 | 0 | — |
| [All Decisions](../adr/index.md) | 2026-12-27 | 6 | 0 | — |
| [Recurring Failure Classes](../claude/review/failure-classes.md) | 2026-12-27 | 21 | 0 | — |
| [Claude Code Services on the Hosts](../claude/sessions/claude-code-host-units.md) | 2026-12-27 | 72 | 0 | — |
| [CI Speed and Limits](../deploy/ci/ci-throughput.md) | 2026-12-27 | 40 | 0 | — |
| [GitHub API Quota](../deploy/ci/github-quota.md) | 2026-12-27 | 9 | 0 | — |
| [The Deploy Page](../deploy/landing/deploy-page.md) | 2026-12-27 | 37 | 0 | — |
| [How Landing Is Built](../deploy/landing/landing-architecture.md) | 2026-12-27 | 21 | 0 | — |
| [Secret Rotation](../deploy/secret-rotation.md) | 2026-12-27 | 23 | 0 | — |
| [Authelia Sessions and Second Factors](../edge/authelia-sessions-and-crowdsec-init.md) | 2026-12-27 | 12 | 0 | — |
| [What Every Host Runs](../hosts/host-baseline-record.md) | 2026-12-27 | 21 | 0 | — |
| [k3s Backups and Checks on the Hosts](../hosts/k3s-node-plane-crons-and-incidents.md) | 2026-12-27 | 18 | 0 | — |
| [Raspberry Pi Tuning](../hosts/pi-host-tuning-record.md) | 2026-12-27 | 12 | 0 | — |
| [Security Tools](../hosts/security-tools.md) | 2026-12-27 | 12 | 0 | — |
| [Alert Rules](../monitoring/alerting/alert-plane-rules.md) | 2026-12-27 | 46 | 0 | — |
| [Alert Runbooks](../monitoring/alerting/alert-runbooks.md) | 2026-12-27 | 33 | 0 | — |
| [Healthchecks.io Missed-Run Alerts](../monitoring/alerting/healthchecks-io-deadman.md) | 2026-12-27 | 12 | 0 | — |
| [Monitor Bridge Checks](../monitoring/observability/monitor-bridge-checks.md) | 2026-12-27 | 23 | 0 | — |
| [How Monitor Bridge Works](../monitoring/observability/monitor-bridge-internals.md) | 2026-12-27 | 43 | 0 | — |
| [Dashboards and Telemetry](../monitoring/observability/observability-dashboards.md) | 2026-12-27 | 18 | 0 | — |
| [Break Glass](../recovery/break-glass.md) | 2026-12-27 | 52 | 0 | — |
| [Longhorn Restore Drill](../recovery/drills/longhorn-restore-drill-record.md) | 2026-12-27 | 25 | 0 | — |
| [Longhorn Disaster Recovery](../recovery/longhorn-disaster-recovery.md) | 2026-12-27 | 24 | 0 | — |
| [Upgrading k3s](../recovery/upgrades/k3s-upgrade.md) | 2026-12-27 | 22 | 0 | — |
| [Upgrading Longhorn](../recovery/upgrades/longhorn-upgrade.md) | 2026-12-27 | 17 | 0 | — |
| [Python Code Organization](../repo/python-code-organization.md) | 2026-12-27 | 45 | 0 | — |
| [Renovate Agent](../repo/renovate/renovate-agent-bounds-and-digest.md) | 2026-12-27 | 41 | 0 | — |
| [Restoring Terraria](../services/games/terraria-restore.md) | 2026-12-27 | 6 | 0 | — |
| [Headlamp Plugins and Login](../services/headlamp-oidc-and-plugins.md) | 2026-12-27 | 9 | 0 | — |
| [qBittorrent VPN and Settings](../services/media/qbittorrent-vpn-and-prefs.md) | 2026-12-27 | 7 | 0 | — |
