---
generated_from: scripts/docs/reference/scripts.py
generated_at: 2026-12-29 16:58 UTC
generated_sha: 1e7eb7030
---

??? note "Generated page: how to change it"
    This page is rendered from this repository by `scripts/docs/reference/scripts.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# Scripts

99 script(s) in `scripts/` that something or someone runs. Each summary is the script's own module docstring — change the docstring to change this page.

490 module(s) that are only imported are left out. Each is under `scripts/`, and its module docstring says what it holds.

The sections below split them by **how each one is run**, which is derived from the tree rather than declared: a timer, a `prek.toml` entry, a workflow step, a Claude hook, a role's template or file, or another script that runs it. The *Reached by* column is the evidence, so a wrong answer is a wrong answer about a real file. The filter bar above the first table narrows all three at once: by section, by directory, or by any text in a row. A header click sorts by that column.

!!! note "What this page does not tell you"
    Whether a script is safe to run. The summary is whatever its author wrote, and nothing here judges blast radius. For the ones that run unattended, and which of those change state, see [Scheduled jobs](crons.md).

!!! note "Where the Tests column looks"
    Only for a `test_<name>.py` in the script's `tests/` sibling or beside it, or, for a module inside a `*_lib` package or one of its subpackages, in the `tests/` beside that package, where `test_<family>_<name>.py` also counts: `land_lib/ci.py` is tested by `test_land_ci.py`. A script with an empty cell may still be exercised elsewhere: a module split out of a facade is run by the facade's suite. The column says where a script's own suite lives, not whether anything reaches it.


## Run automatically, on a schedule

21 script(s) — a timer runs it unattended.

| Script | Directory | What it does | Reached by | Tests | Exit codes |
|---|---|---|---|---|---|
| `scripts/backup/b2_extend_retention.py` | backup | Extend the Object Lock retention of every Longhorn object in the B2 weekly bucket. | timer: homelab-b2-retention.service.j2 | `test_b2_extend_retention.py` | — |
| `scripts/dev/backprop.py` | dev | Turn production signal that misses its target into findings in the register. | timer: homelab-backprop.service.j2 | — | — |
| `scripts/docs/build_docs.py` | docs | Regenerate the reference pages, then build the docs site with Zensical. | timer: homelab-docs-refresh.service.j2 (via docs-refresh.sh.j2) | `test_build_docs.py` | [0, 1, 2, 3, 64](#scriptsdocsbuild_docspy) |
| `scripts/docs/reference/critical_memory.py` | docs | Generates docs/assets/generated/critical-memory-p95.json, the tiered pods' memory p95. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/docs/reference/crons.py` | docs | Generate docs/reference/crons.md — every systemd timer the host packages ship. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/docs/reference/decisions.py` | docs | Generate docs/reference/decisions.md — every `# DECIDED:` marker in the tree. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/dev/findings.py` | dev | File, re-observe, escalate and close Claude's unfixed findings as GitHub Issues. | timer: homelab-board-sync.service.j2 (via board-sync.sh.j2) | `test_findings.py` | [0, 1, 3, 64](#scriptsdevfindingspy) |
| `scripts/docs/reference/freshness.py` | docs | Generates docs/reference/freshness.md, ranking hand-written pages by source staleness. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/docs/gen_doc_fragments.py` | docs | Generate the fact tables the hand-written docs transclude. | build_docs.py (a timer runs it unattended) | `test_gen_doc_fragments.py` | — |
| `scripts/docs/reference/hosts.py` | docs | Generate docs/reference/hosts.md — the hosts and what each one is. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/dev/k8s_autodeploy_counts.py` | dev | Print the k8s `k8s_autodeploy` stance counts, or the denylist, measured off the tree. | gen_doc_fragments.py (a timer runs it unattended) | — | — |
| `scripts/docs/reference/networking.py` | docs | Generate docs/reference/networking.md — what is routed, and what fronts it. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/diagnostics/probe.py` | diagnostics | Read-only homelab diagnostics. | decisions.py (a timer runs it unattended) | `test_probe.py` | [0, 1, 3, 64, 75](#scriptsdiagnosticsprobepy) |
| `scripts/deploy_tools/publish_pr.py` | deploy_tools | Publish a cron's local commit as a pull request, and start the landing that merges it. | timer: homelab-docs-refresh.service.j2 (via docs-refresh.sh.j2) | `test_publish_pr.py` | [0, 1, 2, 3, 4](#scriptsdeploy_toolspublish_prpy) |
| `scripts/secrets_mgmt/recovery_kit.py` | secrets_mgmt | The off-site recovery kit's refresh date: record it, and check its age. | timer: homelab-secret-rotation-audit.service.j2 (via secret-rotation-audit.sh.j2) | `test_recovery_kit.py` | [0, 1, 64](#scriptssecrets_mgmtrecovery_kitpy) |
| `scripts/docs/reference/scripts.py` | docs | Generate docs/reference/scripts.md — every script you run and what it is for. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/secrets_mgmt/secret_rotation.py` | secrets_mgmt | Secret rotation registry: audit + staggered due dates for the secrets in secrets/values/. | timer: homelab-secret-rotation-audit.service.j2 (via secret-rotation-audit.sh.j2) | `test_secret_rotation.py` | [0, 1, 64](#scriptssecrets_mgmtsecret_rotationpy) |
| `scripts/docs/reference/secrets.py` | docs | Generate docs/reference/secrets.md — the secret ROTATION REGISTRY, never any value. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/docs/service_catalog.py` | docs | Generate docs/reference/services.md, the page answering "what runs in this homelab". | build_docs.py (a timer runs it unattended) | `test_service_catalog.py` | — |
| `scripts/docs/reference/size.py` | docs | Generates docs/reference/size.md, the repo's size today and 30 and 90 days earlier. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/docs/reference/state.py` | docs | Generates docs/reference/state.md, "State of the lab" -- one row per autonomous loop. | build_docs.py (a timer runs it unattended) | — | — |

## Run automatically, on a commit, CI run, deploy or session

46 script(s) — every commit, CI run, deploy or Claude session runs it.

| Script | Directory | What it does | Reached by | Tests | Exit codes |
|---|---|---|---|---|---|
| `scripts/validate/actionlint_dollar_refs.py` | validate | Run actionlint over a copy of `.github/` whose `uses: $/` refs read `uses: ./`. | prek hook (every commit) | — | — |
| `scripts/dev/affected_tests.py` | dev | Record what each test module depends on, and say which modules a diff can affect. | CI: pytest-sweep.yml | — | — |
| `scripts/validate/alert_rules.py` | validate | Check the alert plane's inputs and the Alloy and collector configs with the tools that load them. | prek hook (every commit) | — | — |
| `scripts/validate/alert_tools.sh` | validate | Provision promtool, amtool, pint, lokitool, alloy and otelcol-contrib, then run one of them. | alert_rules.py (every commit, CI run, deploy or Claude session runs it) | — | — |
| `scripts/validate/asset_pins.py` | validate | Fetch every pinned download in the roles' and host components' defaults and check its checksum. | renovate_extract.py (every commit, CI run, deploy or Claude session runs it) | — | — |
| `scripts/dev/autodeploy_renovate_paths.py` | dev | Write the paths Renovate must not automerge into renovate.json, from each role's flag. | prek hook (every commit) | — | — |
| `scripts/deploy_tools/ci_images.py` | deploy_tools | The promote workflow's built images: reuse each one's digest, or push its context to GHCR. | CI: ci.yml | `test_ci_images.py` | — |
| `scripts/validate/cluster_pins.py` | validate | Refuse a PR that moves a forward-only cluster pin the wrong way. | CI: ci.yml | — | — |
| `scripts/renderer/deletion_drill.py` | renderer | Fixture bundles and verdicts for the Flux deletion drill (`flux-deletion-drill.yml`). | CI: flux-deletion-drill.yml | `test_deletion_drill.py` | — |
| `scripts/docs/doc_values.py` | docs | Rewrite each value a hand-written doc states in a sentence to what the tree holds. | prek hook (every commit) | `test_doc_values.py` | — |
| `scripts/dev/duplicate_blocks.py` | dev | Fail on a duplicated block of non-test Python that the baseline does not hold. | CI: pytest-sweep.yml | `test_duplicate_blocks.py` | — |
| `scripts/dev/fact_status.py` | dev | Lint, report and diff notice for the fact stores — the one entry point. | prek hook (every commit) | — | [0, 1, 64, 2](#scriptsdevfact_statuspy) |
| `scripts/deploy_tools/fresh_cluster_drill.py` | deploy_tools | The fresh-cluster case of the Flux deletion drill (`flux-deletion-drill.yml`). | CI: flux-deletion-drill.yml | `test_fresh_cluster_drill.py` | — |
| `scripts/dev/gen_hook_settings.py` | dev | Render the `hooks` key of `.claude/settings.json` from the hook files' own declarations. | prek hook (every commit) | `test_gen_hook_settings.py` | — |
| `scripts/dev/gen_host_rules.py` | dev | Render observability's host-plane rule groups from their tables. | prek hook (every commit) | `test_gen_host_rules.py` | — |
| `scripts/docs/gen_role_glance.py` | docs | Generate the mechanical half of every role's `## At a glance` block, in place. | prek hook (every commit) | `test_gen_role_glance.py` | — |
| `scripts/validate/grafana_dashboard_uids.py` | validate | Validate that every provisioned Grafana dashboard's datasource uid resolves to a real one. | prek hook (every commit) | — | — |
| `scripts/dev/held_branches.py` | dev | Print the session branches the worktree pruner must not delete in this repo, one per line. | stale_branches.py (every commit, CI run, deploy or Claude session runs it) | `test_held_branches.py` | — |
| `scripts/renderer/homelab_render.py` | renderer | homelab-render: render the k8s manifests and the host packages from the git tree alone. | CI: ci.yml | — | [0, 1, 2, 64](#scriptsrendererhomelab_renderpy) |
| `scripts/validate/host_package_cases.py` | validate | Run the host_packages job's container cases: the updater against real apt, dpkg and systemd. | CI: ci.yml | — | — |
| `scripts/validate/host_packages.py` | validate | Render, diff and lint the host packages: the checks behind CI's `host_packages` job. | CI: ci.yml | — | — |
| `scripts/validate/jinja_bash_collisions.py` | validate | Flag bash's `${#var}` length expansion in a Jinja template, before anything renders it. | prek hook (every commit) | — | — |
| `scripts/validate/k3s_binary_sum.py` | validate | Refuse a PR that moves `k3s_version` and leaves `k3s_binary_sha256_amd64` unchanged. | CI: ci.yml | — | — |
| `scripts/deploy_tools/land.py` | deploy_tools | Follow a merged PR through to a verified deploy, in one invocation. | land.sh (every commit, CI run, deploy or Claude session runs it) | — | — |
| `scripts/deploy_tools/land.sh` | deploy_tools | the entry point every doc, skill and hook names; it execs land.py beside it. | Claude hook: fanout-stop.py | — | [0, 1, 64, 75, 77](#scriptsdeploy_toolslandsh) |
| `scripts/dev/prek_durations.py` | dev | Print the slowest prek hooks of one run as a Markdown table, read from prek's trace log. | CI: ci.yml | — | — |
| `scripts/deploy_tools/promote.py` | deploy_tools | Decide which published master commit the cluster's `prod` tag moves to, wait on it, prune. | CI: ci.yml | — | — |
| `scripts/dev/pytest_shard.py` | dev | Split the pytest suite into N fixed shards of whole test modules, for CI's matrix. | CI: ci.yml | — | — |
| `scripts/dev/reject_robot_emoji.py` | dev | Reject a commit message that holds the robot emoji (U+1F916). | prek hook (every commit) | `test_reject_robot_emoji.py` | — |
| `scripts/validate/render_diff_gates.py` | validate | Refuse a PR whose render diff Flux would apply unsafely. | CI: ci.yml | — | — |
| `scripts/validate/render_templates.py` | validate | Render the repo's Jinja templates family by family, and check what each family renders. | prek hook (every commit) | — | — |
| `scripts/dev/renovate_branch_sweep.py` | dev | Census the `renovate/*` branches no open PR and no Dependency Dashboard entry speaks for. | stale_branches.py (every commit, CI run, deploy or Claude session runs it) | `test_renovate_branch_sweep.py` | [0, 2, 64](#scriptsdevrenovate_branch_sweeppy) |
| `scripts/validate/renovate_config.sh` | validate | Install a freshly-resolved Renovate, riding out npm's publish window, and run the checks named. | renovate_extract.py (every commit, CI run, deploy or Claude session runs it) | — | — |
| `scripts/validate/renovate_extract.py` | validate | Check Renovate's own extract of this repo against the expected-dependency table. | CI: ci.yml | — | — |
| `scripts/validate/root_ignored_files.py` | validate | Flag a root-level file that `.gitignore`'s `/*` rule hides from git. | prek hook (every commit) | — | — |
| `scripts/dev/run_slot.py` | dev | Run a heavy command in one of daniel-box's test slots, or show who holds them. | Claude hook: block-footguns.py | `test_run_slot.py` | — |
| `scripts/dev/scheduled_report.py` | dev | Report a scheduled workflow's result on master as one GitHub issue per report. | CI: flux-deletion-drill-weekly.yml | `test_scheduled_report.py` | — |
| `scripts/secrets_mgmt/secret.py` | secrets_mgmt | secret: one SOPS file per secret, under `secrets/values/`. | prek hook (every commit) | `test_secret.py` | — |
| `scripts/dev/session_milestone.py` | dev | Files a pull request under its session milestone, and closes a milestone once it is done. | CI: session-milestone.yml | `test_session_milestone.py` | — |
| `scripts/renderer/shadow_diff.py` | renderer | Shadow-render tooling beside `homelab-render`: the stub file, a tree's digest, the round trip. | CI: ci.yml | — | [0, 1, 2, 64](#scriptsrenderershadow_diffpy) |
| `scripts/dev/stale_branches.py` | dev | Report the branches on origin that no open PR and no claim holds, idle for a week or more. | CI: stale-branches.yml | `test_stale_branches.py` | — |
| `scripts/dev/tested_tree.py` | dev | Say whether a CI run would test a tree that a green PR run already tested. | CI: ci.yml | `test_tested_tree.py` | — |
| `scripts/dev/tighten_ratchets.py` | dev | Lower every ratchet allowlist entry to what its file is today. | prek hook (every commit) | — | — |
| `scripts/dev/type_check.py` | dev | Type-check the Python a change can affect, with pyright. | prek hook (every commit) | `test_type_check.py` | — |
| `scripts/validate/vale.sh` | validate | Provision the pinned Google style package, then run Vale over the files prek hands us. | prek hook (every commit) | — | — |
| `scripts/home_assistant/validate_ha_config.py` | home_assistant | Lightweight structural validation of the Home Assistant config — no Docker, no HA dependency. | prek hook (every commit) | `test_validate_ha_config.py` | — |

## Run by hand

32 script(s) — a person runs it.

| Script | Directory | What it does | Reached by | Tests | Exit codes |
|---|---|---|---|---|---|
| `scripts/dev/fanout_lib/autoland.py` | dev | Say who each finished fan-out batch's open PR waits on. It lands nothing. | no automated caller in the tree | `test_fanout_autoland.py` | — |
| `scripts/validate/cluster_dry_run.py` | validate | Dry-run the branch's k8s render against the live API server, with no secret decrypted. | no automated caller in the tree | — | — |
| `scripts/dev/deploy_ui_preview.py` | dev | Serve this checkout's deploy page with live data, so a page change can be seen before a merge. | no automated caller in the tree | `test_deploy_ui_preview.py` | — |
| `scripts/dev/duplicate_tests.py` | dev | List the test functions whose bodies are identical, grouped. | no automated caller in the tree | `test_duplicate_tests.py` | — |
| `scripts/backup/etcd_restore_drill.sh` | backup | prove an off-box etcd snapshot actually restores, without an outage. | host_inputs.py (a person runs it) | — | — |
| `scripts/grafana/export_grafana_dashboards.py` | grafana | Export the Grafana dashboards from the live DB into code. | no automated caller in the tree | `test_export_grafana_dashboards.py` | — |
| `scripts/dev/fanout.py` | dev | The issue-fanout tooling: place batches, wait on them, run a review unit, sum the reviews. | clean.py (a person runs it) | — | — |
| `scripts/diagnostics/flux_wait.py` | diagnostics | The `flux` source for cc-wait: one Flux Kustomization, Ready at an expected commit. | no automated caller in the tree | — | — |
| `scripts/dev/label_worktree.py` | dev | Label this worktree with what it works on, for a worktree whose name Claude Code chose. | no automated caller in the tree | `test_label_worktree.py` | — |
| `scripts/deploy_tools/land_lib/land_probe.py` | deploy_tools | The `land` source for cc-wait: one detached landing's state, read from its log. | no automated caller in the tree | `test_land_probe.py` | — |
| `scripts/diagnostics/landing_clear.py` | diagnostics | The `landing-clear` source for cc-wait: whether anything in CLAUDE.md's *When to wait* blocks. | no automated caller in the tree | `test_landing_clear.py` | — |
| `scripts/backup/longhorn_reap.py` | backup | Delete Longhorn Backup and Snapshot objects that no RecurringJob will ever prune. | backups.py (a person runs it) | — | — |
| `scripts/dev/new_k8s_service.py` | dev | Scaffold a k3s service role from its name, image and port, instead of copying a sibling. | no automated caller in the tree | `test_new_k8s_service.py` | — |
| `scripts/dev/pipeline_timeline.py` | dev | Join each merged PR's stage timestamps into one row, and keep a dated snapshot of them. | no automated caller in the tree | `test_pipeline_timeline.py` | — |
| `scripts/diagnostics/postflight.py` | diagnostics | Verify the post-deploy setup that no deploy can do (docs/recovery/after-the-first-deploy.md). | no automated caller in the tree | `test_postflight.py` | — |
| `scripts/dev/pr_changed_files.sh` | dev | List the files a pull request changes, and say whether its scoped CI run can be trusted. | no automated caller in the tree | — | — |
| `scripts/backup/purge_hidden_versions.py` | backup | Delete the hidden versions of pruned Longhorn objects in the B2 weekly bucket now. | no automated caller in the tree | `test_purge_hidden_versions.py` | — |
| `scripts/validate/refresh_vendored_schemas.py` | validate | Re-download the vendored JSON schemas this repo checks rendered config against. | no automated caller in the tree | `test_refresh_vendored_schemas.py` | — |
| `scripts/dev/renovate_rebase.py` | dev | Tick the rebase checkbox in a Renovate PR's body so Renovate refreshes the branch. | no automated caller in the tree | `test_renovate_rebase.py` | [0, 1, 2, 3, 64](#scriptsdevrenovate_rebasepy) |
| `scripts/dev/repo_guards.py` | dev | Run the repo-wide guards that no test beside a change reaches, once before opening a PR. | brief.py (a person runs it) | `test_repo_guards.py` | — |
| `scripts/dev/run_as_cron.sh` | dev | run a command in the environment cron actually gives it. | no automated caller in the tree | `test_run_as_cron.py` | — |
| `scripts/deploy_tools/runbook_gates.py` | deploy_tools | Run one runbook's stop conditions in order, exit code naming the first failure. | etcd_restore.py (a person runs it) | — | [0, 64, 69](#scriptsdeploy_toolsrunbook_gatespy) |
| `scripts/freshrss/scrape_feed.py` | freshrss | Find a feed source for a site without RSS, and check FreshRSS XPath scraping rules. | no automated caller in the tree | `test_scrape_feed.py` | — |
| `scripts/backup/seed_volume_backup.py` | backup | Give one Longhorn volume its first backup now, instead of waiting for its recurring job. | no automated caller in the tree | — | — |
| `scripts/z2m/set_device_option.sh` | z2m | set one Zigbee2MQTT device option over MQTT and confirm it applied. | no automated caller in the tree | `test_set_device_option.py` | — |
| `scripts/renderer/standalone_map.py` | renderer | Write the standalone-value guard's key map from a placeholder render. | no automated caller in the tree | — | — |
| `scripts/diagnostics/storage_smoke.py` | diagnostics | Prove Longhorn can bind a volume on a new cluster, by binding one and removing it. | no automated caller in the tree | `test_storage_smoke.py` | — |
| `scripts/diagnostics/ui_login.py` | diagnostics | Mint a Playwright storage-state file holding a logged-in Authelia session. | ui_mcp.sh (a person runs it) | `test_ui_login.py` | — |
| `scripts/diagnostics/ui_mcp.sh` | diagnostics | Launch @playwright/mcp against this homelab's LAN routes. | no automated caller in the tree | — | — |
| `scripts/dev/vendor_manifest.py` | dev | Vendor an upstream manifest or Traefik plugin into a role, pinned to a sha256 of its bytes. | no automated caller in the tree | `test_vendor_manifest.py` | — |
| `scripts/backup/volume_revert.py` | backup | Revert one service's Longhorn volumes to the snapshot its `<tag>-snapshot` Job took. | stateful.py (a person runs it) | — | — |
| `scripts/dev/why.py` | dev | Print why a line is there: the note over it as first written, and that commit's message. | no automated caller in the tree | `test_why.py` | — |

## Exit codes

15 entry point(s) declare a contract in `scripts/lib/exit_codes.py`, which is where these tables are rendered from. Every other script here exits 0 or non-zero and says nothing more; 64 is a usage error and 75 a temporary failure wherever they appear, because each family names the same spine.


### `scripts/deploy_tools/land.sh`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `LAND_SETTLED` | deployed and settled or with a declared outage, or nothing to deploy. | — |
| 1 | `LAND_FAILED` | CI red or unproven, a change needing a hand, a tag no k8s entry declares, a held or failed promotion, a failed health gate, or a PR closed, conflicting or with red CI. | — |
| 64 | `LAND_BAD_ARGS` | the command line is wrong. | — |
| 75 | `LAND_GAVE_UP` | gave up waiting — a budget elapsed, no promotion covered the merge in time, the health gate could not read its store, or no host package containing the merge is published, or another landing of the PR is live, so no landing started. | — |
| 77 | `LAND_NEEDS_APPROVAL` | the landing policy needs the operator's approval of the head, and nothing merged. | — |

### `scripts/deploy_tools/await_ci.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `CI_GREEN` | every required check on the SHA concluded green. | — |
| 1 | `CI_RED` | a required check concluded red. | — |
| 2 | `CI_DISARMED` | the CI gate is disarmed and checks nothing. | — |
| 4 | `CI_UNPROVEN` | no CI verdict can ever arrive for the SHA. | — |
| 75 | `CI_PENDING` | the budget elapsed with checks still running. | — |

### `scripts/deploy_tools/publish_pr.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `PUBLISH_PUBLISHED` | `publish`: pushed and a PR is open. | — |
| 1 | `PUBLISH_STILL_LOCAL` | `publish`: the commit is still local and there is nothing to clean up on origin. `unlanded`: origin was unreadable. | — |
| 2 | `PUBLISH_PUSHED_NO_PR` | `publish`: pushed but no PR was opened. `unlanded`: a PR is open. | — |
| 3 | `UNLANDED_NO_PR` | `unlanded`: a branch with no PR. | — |
| 4 | `UNLANDED_PR_RED` | `unlanded`: a PR with a failed check, or a conflicting PR whose close failed. | — |

### `scripts/diagnostics/probe.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `PROBE_OK` | the probe read its source and observed nothing wrong. | — |
| 1 | `PROBE_FAILED` | the probe read its source and observed a bad verdict. | The lines above the verdict name what failed. |
| 3 | `PROBE_NOT_APPLICABLE` | `health`: the tag names nothing to check, so a deploy gate skips it. | — |
| 64 | `PROBE_USAGE_ERROR` | an argument the probe cannot act on, so it read nothing. | stderr names the argument and the forms it accepts. Fix the invocation; a retry of the same one never succeeds. |
| 75 | `PROBE_UNREADABLE` | the probe could not read its source, so it observed nothing. | stderr carries the failed read. Retry once the source answers; this is not a verdict about the thing probed. |

### `scripts/dev/fanout_lib/place.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `FANOUT_PLACE_OK` | `launch`: every batch launched with every issue claimed. `status`: every batch is running unthrottled, done, landed or cleaned. | — |
| 1 | `FANOUT_PLACE_FAILED` | `launch`: refused before placing (a claim holder, a live batch, an issue fetch or label, a solo-only or shared-file issue), or a batch failed to launch. `status`: a batch is parked, needs-input, no-pr, no-verdict, no-report or throttled. `stop`: a stop timed out or failed, or a release failed. `stop`, `abandon` and `resume`: the run has no such batch. | stderr names the refusal; for `status`, read the batch's line. |
| 3 | `FANOUT_PLACE_NOTHING_PLACED` | `launch` placed nothing: no host had headroom, the ssh budget or the live-batch cap refused, or every issue's claim was refused. | — |
| 4 | `FANOUT_PLACE_NO_HOST_READABLE` | no host's headroom could be read. | — |
| 5 | `FANOUT_PLACE_BATCH_FAILED` | `status`: a batch failed: its unit exited non-zero or its session set is_error. | Read the stderr tail on the batch's line. |
| 6 | `FANOUT_PLACE_NO_SIGNING_HOST` | no candidate host signs commits GitHub verifies, or the registered signing keys could not be read. | — |
| 7 | `FANOUT_PLACE_PARTLY_LAUNCHED` | `launch` started batches, but at least one issue's claim was refused and dropped. | Each `dropped` line on stderr names an issue no batch carries. |
| 8 | `FANOUT_PLACE_LOCK_TIMEOUT` | `launch` did nothing: another launch held the launch lock for the whole wait. | stderr names the holder's pid and run; run `launch` again once it has ended. |
| 64 | `FANOUT_PLACE_BAD_ARGS` | the command line is wrong: a malformed --batch, an unregistered --repo, or a run-id with no manifest. | — |
| 75 | `FANOUT_PLACE_UNREAD` | `status`: a host could not be read (a timeout or a refused ssh) and no batch reported anything worse. | Run `status` again; the batches on that host may still be running. |

### `scripts/docs/build_docs.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `BUILD_DOCS_OK` | every generator ran and the site built. | — |
| 1 | `BUILD_DOCS_CRASHED` | build_docs itself crashed. | — |
| 2 | `BUILD_DOCS_GENERATOR_FAILED` | one or more generators failed, so the published pages are incomplete. It wins over 3 when both halves fail. | — |
| 3 | `BUILD_DOCS_SITE_FAILED` | every generator ran but the site build failed, so the docs site still serves its previous build. | — |
| 64 | `BUILD_DOCS_BAD_ARGS` | the command line is wrong. | — |

### `scripts/dev/findings.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `FINDINGS_OK` | done. | — |
| 1 | `FINDINGS_FAILED` | gh failed, or `reap` refused a git read failure rather than call it "nothing is claimed". | — |
| 3 | `FINDINGS_REFUSED` | nothing was written because the issue refuses it: closed, manual, deferred, outside the register, held by another worktree, not claimed, or lost a race. | — |
| 64 | `FINDINGS_BAD_ARGS` | the command line is wrong, including a --worktree name the claim trailer could not carry. | — |

### `scripts/dev/fact_status.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `FACT_STATUS_OK` | `lint` found no error rule, or `report` or `notice` ran. | — |
| 1 | `FACT_STATUS_LINT_FAILED` | `lint` found an error rule. | — |
| 64 | `FACT_STATUS_BAD_ARGS` | the command line is wrong. | — |
| 2 | `FACT_STATUS_BAD_REF` | `notice` found no merge base. | — |

### `scripts/deploy_tools/runbook_gates.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `RUNBOOK_GATES_OK` | every gate run passed. | — |
| 64 | `RUNBOOK_GATES_BAD_ARGS` | the command line is wrong, including a missing or unknown runbook. | — |
| 69 | `RUNBOOK_GATES_UNAVAILABLE` | the cluster could not be asked, so no gate graded anything. | Check that kubectl is installed and the kubeconfig names the production cluster, then re-run. |

### `scripts/secrets_mgmt/secret_rotation.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `SECRET_ROTATION_OK` | done. | — |
| 1 | `SECRET_ROTATION_FAILED` | the registry is out of sync or a row carries a tier with no cadence under --check, or the audit reads down under --verdict. | — |
| 64 | `SECRET_ROTATION_BAD_ARGS` | the command line is wrong: a name or date the subcommand refuses. | — |

### `scripts/secrets_mgmt/recovery_kit.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `RECOVERY_KIT_OK` | the kit is within its age limit, or `record` wrote the stamp. | — |
| 1 | `RECOVERY_KIT_STALE` | `check` found the stamp missing, unreadable, in the future or past the age limit. | — |
| 64 | `RECOVERY_KIT_BAD_ARGS` | the command line is wrong, including a `record --date` after today. | — |

### `scripts/dev/renovate_rebase.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `RENOVATE_REBASE_OK` | ticked, already ticked, or reticked. | — |
| 1 | `RENOVATE_REBASE_NO_CHECKBOX` | the PR body carries no rebase checkbox. | — |
| 2 | `RENOVATE_REBASE_GH_FAILED` | `gh` failed; its stderr is printed. | — |
| 3 | `RENOVATE_REBASE_SOAKING` | the PR is still soaking, or under --retick its soak status does not read SUCCESS, so nothing was written. | — |
| 64 | `RENOVATE_REBASE_BAD_ARGS` | the arguments are not one PR number and an optional --retick. | — |

### `scripts/dev/renovate_branch_sweep.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `RENOVATE_SWEEP_OK` | the report printed; an empty orphan set is the healthy answer. | — |
| 2 | `RENOVATE_SWEEP_GH_FAILED` | `gh` or `git` failed, or no open Dependency Dashboard was found. | — |
| 64 | `RENOVATE_SWEEP_BAD_ARGS` | the command line is wrong. | — |

### `scripts/renderer/homelab_render.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `RENDER_OK` | every requested tag or package rendered in DIR. | — |
| 1 | `RENDER_FAILED` | a render or a secret check failed; nothing was written. | The message names the template and the error, or the rule, tag, file and key. |
| 2 | `RENDER_REFUSED` | the render was refused before anything was written. | Pass a fresh stubs file, name only renderable tags or packages that exist, and render into an empty --out. |
| 64 | `RENDER_BAD_ARGS` | the command line is wrong. | — |

### `scripts/renderer/shadow_diff.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `SHADOW_OK` | done, and the subcommand found nothing. | — |
| 1 | `SHADOW_DIFFERENT` | a round-trip difference or a failed fluxprobe case. | — |
| 2 | `SHADOW_REFUSED` | refused: a tree with no cluster/, a busy --out, no flux, or a failed render. | — |
| 64 | `SHADOW_BAD_ARGS` | the command line is wrong. | — |

## Usage

17 script(s) document how to invoke themselves. The rest take `--help`, which every catalogued entry point answers with exit 0 (`scripts/lib/tests/script_census/test_entry_points_answer_help.py`).


### `scripts/docs/build_docs.py`

```
uv run python scripts/docs/build_docs.py                          # default site dir
uv run python scripts/docs/build_docs.py --site-dir /tmp/site
uv run python scripts/docs/build_docs.py --skip-generators        # rebuild only
```

### `scripts/docs/reference/critical_memory.py`

```
uv run python scripts/docs/reference/critical_memory.py \
--out docs/assets/generated/critical-memory-p95.json
```

### `scripts/docs/reference/crons.py`

```
uv run python scripts/docs/reference/crons.py --out docs/reference/crons.md
```

### `scripts/docs/reference/decisions.py`

```
uv run python scripts/docs/reference/decisions.py --out docs/reference/decisions.md
```

### `scripts/docs/doc_values.py`

```
uv run python scripts/docs/doc_values.py   # rewrite, exit 1 if a doc changed
```

### `scripts/dev/fanout.py`

```
fanout.py place read
fanout.py place launch --batch 1345,1386 [--batch 1288] [--host daniel-box] [--no-review]
fanout.py place status <run-id>
fanout.py board
fanout.py probe [--describe] <run-id>...
fanout.py headroom [--describe] [--batches N] [--host HOST]
fanout.py review --batch 1345-1386 --repo DanielH2018/server < .fanout/brief.md
fanout.py stats [--dir DIR ...] [--since YYYY-MM-DD] [--json]
fanout.py land-server [--dry-run]
```

### `scripts/docs/reference/freshness.py`

```
uv run python scripts/docs/reference/freshness.py --out docs/reference/freshness.md
```

### `scripts/docs/gen_doc_fragments.py`

```
uv run python scripts/docs/gen_doc_fragments.py --out-dir docs/assets/generated/fragments
uv run python scripts/docs/gen_doc_fragments.py --fix  # write, exit 1 if any was stale
```

### `scripts/docs/gen_role_glance.py`

```
uv run python scripts/docs/gen_role_glance.py          # write every stale block
uv run python scripts/docs/gen_role_glance.py --check  # list stale docs, write nothing
uv run python scripts/docs/gen_role_glance.py --fix    # write, exit 1 if any was stale
```

### `scripts/docs/reference/hosts.py`

```
uv run python scripts/docs/reference/hosts.py --out docs/reference/hosts.md
```

### `scripts/deploy_tools/land.py`

```
land.sh --pr 574 --since <pre-merge-sha>
land.sh --pr 574 --since <sha> --await-merge   # wait for a PR merged some other way
land.sh --pr 574 --arm-merge --await-merge --since <sha>   # arm the merge INSIDE this script
land.sh --pr 574 --tags sonarr,radarr    # gate these beside the changed set
land.sh --pr 574 --arm-merge --await-merge --detach && cc-wait land 574
# the one-command form: own logfile, shared wait
land.sh --pr 574 --detach --log-dir logs && cc-wait land 574 --log-dir logs
# put the log somewhere else
land.sh --pr 574 --arm-merge --await-merge --fresh
# land from a checkout of origin/master this
# run makes and removes (`land_lib/fresh.py`);
# a landing whose code is older than master's
# does this itself, so the flag is optional
land.sh --regate 574                     # re-run a merged pin bump's gates and
# re-post homelab/upgrade-gates; never merges
land.sh --status                         # every landing's state, the queue and the
# turn's locks as one JSON line; on daniel-box
```

### `scripts/docs/reference/networking.py`

```
uv run python scripts/docs/reference/networking.py --out docs/reference/networking.md
```

### `scripts/dev/new_k8s_service.py`

```
uv run python scripts/dev/new_k8s_service.py miniflux \
--image ghcr.io/miniflux/miniflux:2.2.16@sha256:<digest> --port 8080 \
--authelia one_factor
```

### `scripts/docs/reference/scripts.py`

```
uv run python scripts/docs/reference/scripts.py --out docs/reference/scripts.md
```

### `scripts/docs/reference/secrets.py`

```
uv run python scripts/docs/reference/secrets.py --out docs/reference/secrets.md
```

### `scripts/docs/reference/size.py`

```
uv run python scripts/docs/reference/size.py --out docs/reference/size.md
```

### `scripts/docs/reference/state.py`

```
uv run python scripts/docs/reference/state.py --out docs/reference/state.md
```
