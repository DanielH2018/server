---
generated_from: scripts/docs/reference/scripts.py
generated_at: 2026-12-17 06:17 UTC
generated_sha: 983d69268
---

!!! warning "Generated file — do not edit"
    This page is rendered from this repository by `scripts/docs/reference/scripts.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# Scripts

610 first-party script(s) in `scripts/`. Each summary is the script's own module docstring — change the docstring to change this page.

The sections below split them by **how each one is run**, which is derived from the tree rather than declared: a cron `job:`, a `prek.toml` entry, a workflow step, a Claude hook, an Ansible task, or an import edge. The *Reached by* column is the evidence, so a wrong answer is a wrong answer about a real file. The filter bar above the first table narrows all four at once: by section, by directory, or by any text in a row. A header click sorts by that column.

!!! note "What this page does not tell you"
    Whether a script is safe to run. The summary is whatever its author wrote, and nothing here judges blast radius. For the ones that run unattended, and which of those change state, see [Scheduled jobs](crons.md).

!!! note "Where the Tests column looks"
    Only for a `test_<name>.py` in the script's `tests/` sibling or beside it, or, for a module inside a `*_lib` package or one of its subpackages, in the `tests/` beside that package, where `test_<family>_<name>.py` also counts: `land_lib/ci.py` is tested by `test_land_ci.py`. A script with an empty cell may still be exercised elsewhere: a module split out of a facade is run by the facade's suite. The column says where a script's own suite lives, not whether anything reaches it.


## Run automatically, on a schedule

25 script(s) — a timer runs it unattended.

| Script | Directory | What it does | Reached by | Tests | Exit codes |
|---|---|---|---|---|---|
| `scripts/dev/affected_tests.py` | dev | Record what each test module depends on, and say which modules a diff can affect. | timer: homelab-docs-refresh.service.j2 (via docs-refresh.sh.j2) | — | — |
| `scripts/backup/b2_extend_retention.py` | backup | Extend the Object Lock retention of every Longhorn object in the B2 weekly bucket. | timer: homelab-b2-retention.service.j2 | `test_b2_extend_retention.py` | — |
| `scripts/docs/reference/backlog.py` | docs | Generate docs/reference/backlog.md — the findings Claude filed as GitHub Issues. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/dev/backprop.py` | dev | Turn production signal that misses its target into findings in the register. | timer: homelab-backprop.service.j2 | — | — |
| `scripts/docs/build_docs.py` | docs | Regenerate the reference pages, then build the MkDocs site. | timer: homelab-docs-refresh.service.j2 (via docs-refresh.sh.j2) | `test_build_docs.py` | [0, 1, 2, 3, 64](#scriptsdocsbuilddocspy) |
| `scripts/docs/reference/critical_memory.py` | docs | Generates docs/assets/generated/critical-memory-p95.json, the tiered pods' memory p95. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/docs/reference/crons.py` | docs | Generate docs/reference/crons.md — every systemd timer the host packages ship. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/docs/reference/decisions.py` | docs | Generate docs/reference/decisions.md — every `# DECIDED:` marker in the tree. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/dev/findings.py` | dev | File, re-observe, escalate and close Claude's unfixed findings as GitHub Issues. | timer: homelab-board-sync.service.j2 (via board-sync.sh.j2) | `test_findings.py` | [0, 1, 3, 64](#scriptsdevfindingspy) |
| `scripts/docs/reference/freshness.py` | docs | Generates docs/reference/freshness.md, ranking hand-written pages by source staleness. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/docs/gen_doc_fragments.py` | docs | Generate the fact tables the hand-written docs transclude. | build_docs.py (a timer runs it unattended) | `test_gen_doc_fragments.py` | — |
| `scripts/infra_map/gen_infra_map.py` | infra_map | Render a self-contained HTML map of the homelab infrastructure. | timer: homelab-infra-map.service.j2 | `test_gen_infra_map.py` | [0, 2, 64](#scriptsinframapgeninframappy) |
| `scripts/docs/reference/hosts.py` | docs | Generate docs/reference/hosts.md — the three hosts and what each one is. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/dev/k8s_autodeploy_counts.py` | dev | Print the k8s `k8s_autodeploy` stance counts, or the denylist, measured off the tree. | gen_doc_fragments.py (a timer runs it unattended) | `test_k8s_autodeploy_counts.py` | — |
| `scripts/docs/reference/networking.py` | docs | Generate docs/reference/networking.md — what is routed, and what fronts it. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/diagnostics/probe.py` | diagnostics | Read-only homelab diagnostics. | timer: homelab-b2-budget-listing.service.j2 | `test_probe.py` | [0, 1, 3, 64, 75](#scriptsdiagnosticsprobepy) |
| `scripts/deploy_tools/publish_pr.py` | deploy_tools | Publish a cron's local commit as a pull request, and start the landing that merges it. | timer: homelab-docs-refresh.service.j2 (via docs-refresh.sh.j2) | `test_publish_pr.py` | [0, 1, 2, 3, 4](#scriptsdeploytoolspublishprpy) |
| `scripts/dev/pytest_shard.py` | dev | Split the pytest suite into N fixed shards of whole test modules, for CI's matrix. | timer: homelab-docs-refresh.service.j2 (via docs-refresh.sh.j2) | — | — |
| `scripts/secrets_mgmt/recovery_kit.py` | secrets_mgmt | The off-site recovery kit's refresh date: record it, and check its age. | timer: homelab-secret-rotation-audit.service.j2 (via secret-rotation-audit.sh.j2) | `test_recovery_kit.py` | [0, 1, 64](#scriptssecretsmgmtrecoverykitpy) |
| `scripts/docs/reference/scripts.py` | docs | Generate docs/reference/scripts.md — every first-party script and what it is for. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/secrets_mgmt/secret_rotation.py` | secrets_mgmt | Secret rotation registry: audit + staggered due dates for secrets/secrets.yml. | timer: homelab-secret-rotation-audit.service.j2 (via secret-rotation-audit.sh.j2) | `test_secret_rotation.py` | [0, 1, 64](#scriptssecretsmgmtsecretrotationpy) |
| `scripts/docs/reference/secrets.py` | docs | Generate docs/reference/secrets.md — the secret ROTATION REGISTRY, never any value. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/docs/service_catalog.py` | docs | Generate a single HTML page answering "what runs in this homelab". | build_docs.py (a timer runs it unattended) | `test_service_catalog.py` | — |
| `scripts/docs/reference/size.py` | docs | Generates docs/reference/size.md, the repo's size today and 30 and 90 days earlier. | build_docs.py (a timer runs it unattended) | — | — |
| `scripts/docs/reference/state.py` | docs | Generates docs/reference/state.md, "State of the lab" -- one row per autonomous loop. | build_docs.py (a timer runs it unattended) | — | — |

## Run automatically, on a commit, CI run, deploy or session

41 script(s) — every commit, CI run, deploy or Claude session runs it.

| Script | Directory | What it does | Reached by | Tests | Exit codes |
|---|---|---|---|---|---|
| `scripts/validate/actionlint_dollar_refs.py` | validate | Run actionlint over a copy of `.github/` whose `uses: $/` refs read `uses: ./`. | prek hook (every commit) | — | — |
| `scripts/validate/alert_rules.py` | validate | Check the alert plane's inputs and the Alloy and collector configs with the tools that load them. | prek hook (every commit) | — | — |
| `scripts/validate/alert_tools.sh` | validate | Provision promtool, amtool, pint, lokitool, alloy and otelcol-contrib, then run one of them. | alert_rules.py (every commit, CI run, deploy or Claude session runs it) | — | — |
| `scripts/validate/asset_pins.py` | validate | Fetch every pinned download in the roles' and host components' defaults and check its checksum. | renovate_extract.py (every commit, CI run, deploy or Claude session runs it) | — | — |
| `scripts/deploy_tools/bootstrap_drill.py` | deploy_tools | Fixture bundle and verdicts for the bootstrap drill (D5 step 28, `bootstrap-drill.yml`). | CI: bootstrap-drill.yml | `test_bootstrap_drill.py` | — |
| `scripts/validate/bootstrap_kit.py` | validate | Stock the break-glass kit that `hosts/bootstrap-host.sh --offline` reads, and check its stamp. | CI: pytest-sweep.yml | — | — |
| `scripts/deploy_tools/ci_images.py` | deploy_tools | The promote workflow's `images` job: push each rendered image context to GHCR once (D5.4a2). | CI: ci.yml | `test_ci_images.py` | — |
| `scripts/validate/cluster_pins.py` | validate | Refuse a PR that moves a forward-only cluster pin the wrong way (H1.1f). | CI: ci.yml | — | — |
| `scripts/secrets_mgmt/cluster_vars.py` | secrets_mgmt | cluster_vars: keep the cluster's SOPS files in step with secrets/secrets.yml (slice D3). | prek hook (every commit) | — | — |
| `scripts/renderer/deletion_drill.py` | renderer | Fixture bundles and verdicts for the Flux deletion drill (D6.11, `flux-deletion-drill.yml`). | CI: flux-deletion-drill.yml | `test_deletion_drill.py` | — |
| `scripts/docs/doc_values.py` | docs | Rewrite each value a hand-written doc states in a sentence to what the tree holds. | prek hook (every commit) | `test_doc_values.py` | — |
| `scripts/dev/duplicate_blocks.py` | dev | Fail on a duplicated block of non-test Python that the baseline does not hold. | CI: pytest-sweep.yml | `test_duplicate_blocks.py` | — |
| `scripts/dev/fact_status.py` | dev | Lint, report and diff notice for the fact stores — the one entry point. | prek hook (every commit) | — | [0, 1, 64, 2](#scriptsdevfactstatuspy) |
| `scripts/deploy_tools/fresh_cluster_drill.py` | deploy_tools | The fresh-cluster case of the Flux deletion drill (`flux-deletion-drill.yml`). | CI: flux-deletion-drill.yml | `test_fresh_cluster_drill.py` | — |
| `scripts/dev/gen_hook_settings.py` | dev | Render the `hooks` key of `.claude/settings.json` from the hook files' own declarations. | prek hook (every commit) | `test_gen_hook_settings.py` | — |
| `scripts/dev/gen_host_rules.py` | dev | Render observability's host-plane rule groups from their tables. | prek hook (every commit) | `test_gen_host_rules.py` | — |
| `scripts/docs/gen_role_glance.py` | docs | Generate the mechanical half of every role's `## At a glance` block, in place. | prek hook (every commit) | `test_gen_role_glance.py` | — |
| `scripts/validate/grafana_dashboard_uids.py` | validate | Validate that every provisioned Grafana dashboard's datasource uid resolves to a real one. | prek hook (every commit) | — | — |
| `scripts/renderer/homelab_render.py` | renderer | homelab-render: render the k8s manifests and the host packages from the git tree alone. | CI: bootstrap-drill.yml | — | [0, 1, 2, 64](#scriptsrendererhomelabrenderpy) |
| `scripts/validate/host_package_cases.py` | validate | Run the host_packages job's container cases: the updater against real apt, dpkg and systemd. | CI: ci.yml | — | — |
| `scripts/validate/host_packages.py` | validate | Render, diff and lint the host packages: the checks behind CI's `host_packages` job. | CI: ci.yml | — | — |
| `scripts/validate/jinja_bash_collisions.py` | validate | Flag bash's `${#var}` length expansion in a Jinja template, before anything renders it. | prek hook (every commit) | — | — |
| `scripts/validate/k3s_binary_sum.py` | validate | Refuse a PR that moves `k3s_version` and leaves `k3s_binary_sha256_amd64` unchanged (H6.3e). | CI: ci.yml | — | — |
| `scripts/deploy_tools/land.py` | deploy_tools | Follow a merged PR through to a verified deploy, in one invocation. | land.sh (every commit, CI run, deploy or Claude session runs it) | — | — |
| `scripts/deploy_tools/land.sh` | deploy_tools | the entry point every doc, skill and hook names; it execs land.py beside it. | Claude hook: fanout-stop.py | — | [0, 1, 64, 75](#scriptsdeploytoolslandsh) |
| `scripts/dev/prek_durations.py` | dev | Print the slowest prek hooks of one run as a Markdown table, read from prek's trace log. | CI: ci.yml | `test_prek_durations.py` | — |
| `scripts/deploy_tools/promote.py` | deploy_tools | Decide which published master commit the cluster's `prod` tag moves to, wait on it, prune. | CI: ci.yml | — | — |
| `scripts/dev/reject_robot_emoji.py` | dev | Reject a commit message that holds the robot emoji (U+1F916). | prek hook (every commit) | `test_reject_robot_emoji.py` | — |
| `scripts/validate/render_diff_gates.py` | validate | Refuse a PR whose render diff Flux would apply unsafely (D4.4, D5.1d, D5.1f, D6.12). | CI: ci.yml | — | — |
| `scripts/validate/render_templates.py` | validate | Render the repo's Jinja templates family by family, and check what each family renders. | prek hook (every commit) | — | — |
| `scripts/validate/renovate_config.sh` | validate | Install a freshly-resolved Renovate, riding out npm's publish window, and run the checks named. | renovate_extract.py (every commit, CI run, deploy or Claude session runs it) | — | — |
| `scripts/validate/renovate_extract.py` | validate | Check Renovate's own extract of this repo against the expected-dependency table. | CI: ci.yml | — | — |
| `scripts/validate/root_ignored_files.py` | validate | Flag a root-level file that `.gitignore`'s `/*` rule hides from git. | prek hook (every commit) | — | — |
| `scripts/dev/scheduled_report.py` | dev | Report a scheduled workflow's result on master as one GitHub issue per report. | CI: host-test-image.yml | `test_scheduled_report.py` | — |
| `scripts/dev/session_milestone.py` | dev | Files a pull request under its session milestone, and closes a milestone once it is done. | CI: session-milestone.yml | `test_session_milestone.py` | — |
| `scripts/renderer/shadow_diff.py` | renderer | Shadow-render tooling beside `homelab-render`: the stub file, a tree's digest, the round trip. | CI: ci.yml | — | [0, 1, 2, 64](#scriptsrenderershadowdiffpy) |
| `scripts/dev/smoke_extract.py` | dev | Extract the container image references a unified git diff adds and does not also remove. | CI: image-smoke.yml | `test_smoke_extract.py` | — |
| `scripts/dev/tested_tree.py` | dev | Say whether a CI run would test a tree that a green PR run already tested. | CI: ci.yml | `test_tested_tree.py` | — |
| `scripts/dev/tighten_ratchets.py` | dev | Lower every ratchet allowlist entry to what its file is today. | prek hook (every commit) | — | — |
| `scripts/validate/vale.sh` | validate | Provision the pinned Google style package, then run Vale over the files prek hands us. | prek hook (every commit) | — | — |
| `scripts/home_assistant/validate_ha_config.py` | home_assistant | Lightweight structural validation of the Home Assistant config — no Docker, no HA dependency. | prek hook (every commit) | `test_validate_ha_config.py` | — |

## Imported, never run on their own

507 script(s) — imported by another script — not an entry point.

| Script | Directory | What it does | Reached by | Tests | Exit codes |
|---|---|---|---|---|---|
| `scripts/dev/fanout_lib/abandon.py` | dev | Stop or abandon fan-out batches: `fanout.py place stop` and `fanout.py place abandon`. | imported by place.py | `test_fanout_abandon.py` | — |
| `scripts/validate/alert_conventions.py` | validate | Hold the observability role's Prometheus rule files to the conventions promtool cannot check. | imported by alert_rules.py | — | — |
| `scripts/dev/backprop_lib/alert_signal.py` | dev | The alert signal: alerts that fire and clear past their weekly episode budget. | imported by backprop.py | `test_backprop_alert_signal.py` | — |
| `scripts/diagnostics/probe_lib/alertmanager_api.py` | diagnostics | Alertmanager's silences and inhibitions, which Prometheus' `ALERTS` series cannot show. | imported by health_alerts.py, monitors.py | `test_probe_alertmanager_api.py` | — |
| `scripts/diagnostics/probe_lib/alerts.py` | diagnostics | `probe.py alerts` -- firing-alert history, collapsed to episodes, from Prometheus' `ALERTS`. | imported by alert_signal.py, subcommands.py, triage_signal.py | `test_probe_alerts.py` | — |
| `scripts/dev/fanout_lib/review/api.py` | dev | The review pipeline's public surface: what code outside `fanout_lib/review/` may import. | imported by autoland.py, pipeline_timeline.py, resume.py, review_stats.py, review_unit.py, stops.py | — | — |
| `scripts/diagnostics/probe_lib/arr.py` | diagnostics | `probe.py arr <app> <api-path>` — read-only *arr API GETs against sonarr/radarr/prowlarr/lidarr. | imported by postflight.py, qbit.py, subcommands.py | — | — |
| `scripts/deploy_tools/artifact_retention.py` | deploy_tools | Choose which versions of the manifest artifact `promote.py prune` deletes. | imported by pin_gate.py, pin_reads.py, promote.py, prune.py, reads.py, reset.py, supersede.py, tag_rule.py, verify_promotion.py, wait_reads.py | — | — |
| `scripts/lib/facts/atoms.py` | lib | Resolve a citation against a checkout and hash the thing it names. | imported by lint.py, notice.py | — | — |
| `scripts/renderer/template_filters/authelia_access.py` | renderer | The filter deriving Authelia's per-service access_control rules from containers_list. | imported by guard_jinja_env.py, new_k8s_service.py | — | — |
| `scripts/dev/backprop_lib/autofix_signal.py` | dev | The autofix signal: one reason that keeps making autofix-bridge blocklist releases. | imported by backprop.py | `test_backprop_autofix_signal.py` | — |
| `scripts/deploy_tools/await_ci.py` | deploy_tools | Wait for master CI to reach a verdict on one SHA. | imported by _merge_wait_scenarios.py, batch_github.py, merge.py, stall.py, tools.py | `test_await_ci.py` | [0, 1, 2, 4, 75](#scriptsdeploytoolsawaitcipy) |
| `scripts/lib/b2.py` | lib | One Backblaze B2 native-API session: authorize, list a prefix, delete a version, set a retention. | imported by b2_api.py, b2_drain.py, b2_extend_retention.py, longhorn.py, purge_hidden_versions.py | `test_b2.py` | — |
| `scripts/diagnostics/probe_lib/b2_api.py` | diagnostics | The Longhorn listing from B2 and its parser. | imported by longhorn.py | — | — |
| `scripts/backup/b2_drain.py` | backup | Delete a stranded Longhorn backup prefix directly through the B2 API. | imported by purge_hidden_versions.py | `test_b2_drain.py` | [0, 1, 2, 64](#scriptsbackupb2drainpy) |
| `scripts/diagnostics/probe_lib/b2_ledger.py` | diagnostics | The B2 spend ledger: what maintenance tools spent, since B2 publishes no usage API. | imported by longhorn.py, subcommands.py | `test_probe_b2_ledger.py` | — |
| `scripts/diagnostics/probe_lib/b2_spend.py` | diagnostics | The `b2-spend` report: measured Class B backup spend, per volume and per backup target. | imported by b2_ledger.py | — | — |
| `scripts/backup/longhorn_reap_lib/backups.py` | backup | Delete Longhorn Backup objects that no RecurringJob will ever prune. | imported by longhorn_reap.py | — | — |
| `scripts/dev/fanout_lib/review/base_check.py` | dev | Which of a PR's new tests still pass with its code changes taken out. | imported by _review_fakes.py, batch_run.py, review.py | `test_fanout_base_check.py` | — |
| `scripts/deploy_tools/land_lib/batch.py` | deploy_tools | A landing batch: the drafts in the line, tested with the holder's own in one CI run. | imported by _land_batch_fakes.py, _merge_wait_traces.py, pipeline.py | `test_land_batch.py` | — |
| `scripts/deploy_tools/land_lib/batch_ahead.py` | deploy_tools | The `next` grant's run: a waiting draft starts its batch before the turn frees. | imported by _land_batch_fakes.py, batch.py | `test_land_batch_ahead.py` | — |
| `scripts/dev/fanout_lib/batch_board.py` | dev | `fanout.py board`: each standing batch read from its host alone, for deploy-ui. | no `__main__` guard; imported by test_fanout_batch_board.py | `test_fanout_batch_board.py` | — |
| `scripts/deploy_tools/land_lib/batch_github.py` | deploy_tools | The calls a landing batch makes to GitHub: its branch, its run, its label. | imported by batch.py, batch_ahead.py, batch_stack.py | — | — |
| `scripts/dev/fanout_lib/batch_holds.py` | dev | Which claimed issues a still-running fan-out batch is working, read from the run manifests. | imported by _findings_fakes.py, boundaries.py, claim.py | `test_fanout_batch_holds.py` | — |
| `scripts/deploy_tools/land_lib/batch_members.py` | deploy_tools | Which drafts a landing batch holds: the checks that admit one, and the answers it is sent. | imported by _merge_wait_traces.py, batch.py, batch_ahead.py, batch_stack.py | — | — |
| `scripts/dev/fanout_lib/review/batch_run.py` | dev | One review batch's worktree, record and deadline, and the calls each phase makes there. | imported by api.py, body_refs.py, ci_resume.py, conflict_resume.py, fix_round.py, leftovers.py, review.py, review_ci.py | — | — |
| `scripts/deploy_tools/land_lib/batch_stack.py` | deploy_tools | A batch's CI run: stack the drafts on a branch, open its pull request, wait for its verdict. | imported by batch.py, batch_ahead.py | — | — |
| `scripts/dev/fanout_lib/batch_state.py` | dev | The states `fanout.py place status` reads a batch as, named once. | imported by batch_board.py, clean.py, launch_gates.py, notify.py, review_record.py, status.py, status_view.py, stops.py, wait_probe.py | `test_fanout_batch_state.py` | — |
| `scripts/dev/findings_lib/board.py` | dev | The Server Issue Tracking board, kept equal to each issue's state and claim. | imported by boundaries.py, findings.py, register_cli.py | `test_findings_board.py` | — |
| `scripts/dev/fanout_lib/review/body_refs.py` | dev | Have the implementer rewrite a PR body that carries a closing keyword `land.sh` would refuse. | imported by review.py, review_ci.py | — | — |
| `scripts/validate/validate_lib/bootstrap_age_case.py` | validate | The container case for step 3 of `hosts/bootstrap-host.sh` on an image with no age. | imported by case_groups.py | `test_bootstrap_age_case.py` | — |
| `scripts/validate/validate_lib/bootstrap_case.py` | validate | The container cases for `hosts/bootstrap-host.sh`, against real apt, dpkg and systemd (H7.15a). | imported by bootstrap_age_case.py, bootstrap_repo_case.py, host_package_cases.py | `test_bootstrap_case.py` | — |
| `scripts/validate/validate_lib/bootstrap_plan.py` | validate | The bootstrap cases' plan: each case's host, kit and seed, and the verdict it expects. | imported by bootstrap_case.py, bootstrap_kit.py | — | — |
| `scripts/validate/validate_lib/bootstrap_repo_case.py` | validate | The container case for `hosts/bootstrap-host.sh`'s repository path, against real apt (#6245). | imported by bootstrap_age_case.py, case_groups.py | — | — |
| `scripts/dev/findings_lib/boundaries.py` | dev | Every process boundary `findings.py` crosses, as one injectable object. | imported by _findings_fakes.py, autoland.py, claim.py, claim_cli.py, cli.py, export_cli.py, findings.py, gh_calls.py, history_cli.py, milestone_cli.py, new_issue_probe.py, next_cli.py, register_cli.py, report_cli.py, withhold_cli.py | — | — |
| `scripts/lib/branch_adds.py` | lib | What a branch adds to the tree: its counts, its uncalled names and its raw-dict signatures. | imported by repo_guards.py | `test_branch_adds.py` | — |
| `scripts/dev/fanout_lib/branch_pr.py` | dev | Which PR is a batch's own: the one GitHub holds for its branch, never the first URL in its text. | imported by _fanout_fakes.py, brief.py, launch.py, review.py, status.py, transport.py | `test_fanout_branch_pr.py` | — |
| `scripts/dev/fanout_lib/brief.py` | dev | The brief a headless fan-out agent reads on stdin. | imported by _review_fakes.py, ci_resume.py, claims.py, conflict_resume.py, launch_gates.py, notify.py, place.py, review.py, review_ci.py, review_prompts.py, review_record.py, status.py | `test_fanout_brief.py` | — |
| `scripts/diagnostics/probe_lib/builder.py` | diagnostics | `probe.py builder` — the host-package builder's state, its recent builds and its failures. | imported by host_published.py, host_wait.py, subcommands.py | `test_probe_builder.py` | — |
| `scripts/renderer/renderer_lib/bundle.py` | renderer | The publish bundle beside `DIR/cluster/`: `DIR/flux/` and `DIR/digests.json` (D2.6b). | imported by _bundle_fixtures.py, _job_census.py, _land_wait_fakes.py, bundle_census.py, bundle_gates.py, cluster.py, cronjob_gate.py, deletion_drill.py, homelab_render.py, images.py, k8s.py, object_loss.py, prepull.py, render_diff_gates.py, snapshot.py, soak.py, sops_entries.py, tag_rule.py, targets.py, wait.py | `test_renderer_bundle.py` | — |
| `scripts/deploy_tools/bundle_census.py` | deploy_tools | `promote.py check-bundle`'s census: the bundle's `flux/` holds exactly what its inputs allow. | imported by promote.py | `test_bundle_census.py` | — |
| `scripts/deploy_tools/bundle_gates.py` | deploy_tools | `promote.py check-bundle`'s three publish gates: source, host and no-stub. | imported by bundle_census.py | `test_bundle_gates.py` | — |
| `scripts/renderer/renderer_lib/bundle_readme.py` | renderer | The bundle's root `README.md`: a static note on the layout `bundle.py` writes. | imported by bundle.py | — | — |
| `scripts/validate/validate_lib/case_groups.py` | validate | Run the host package cases' groups concurrently, each in its own scratch directory. | imported by host_package_cases.py | `test_case_groups.py` | — |
| `scripts/docs/catalog_lib/catalog_backup.py` | docs | Longhorn backup tier and what applies one ``containers_list`` entry. | imported by gen_role_glance.py, service_catalog.py | `test_catalog_backup.py` | — |
| `scripts/docs/catalog_lib/catalog_facts.py` | docs | Route and auth-tier derivations for one ``containers_list`` entry. | imported by gen_role_glance.py, service_catalog.py | — | — |
| `scripts/docs/catalog_lib/catalog_model.py` | docs | The service catalogue's row type, its "cannot be derived" marker, and its path anchors. | imported by catalog_backup.py, catalog_facts.py, catalog_render.py, gen_role_glance.py, service_catalog.py | — | — |
| `scripts/docs/catalog_lib/catalog_render.py` | docs | The two renderings of the service catalogue: the MkDocs page and the standalone HTML. | imported by service_catalog.py | — | — |
| `scripts/deploy_tools/chained_timeout.py` | deploy_tools | How long `promote.py verify` waits: the chained timeout (D4.3), capped at VERIFY_CAP_S. | imported by _land_wait_fakes.py, soak.py, storage_rollout.py, verify_promotion.py, wait.py | `test_chained_timeout.py` | — |
| `scripts/deploy_tools/changed_set.py` | deploy_tools | The changed set: which Kustomizations a commit's bundle changes, from two `digests.json` files. | imported by chained_timeout.py, forward_only.py, promote.py, render_diff_gates.py, stateful.py, supersede.py, verify_promotion.py, wait.py | `test_changed_set.py` | — |
| `scripts/lib/check_exporter.py` | lib | The `homelab_check_*` series every check verdict reaches Prometheus as, and a pod exporter for them. | no `__main__` guard; imported by test_check_exporter.py | `test_check_exporter.py` | — |
| `scripts/deploy_tools/land_lib/ci.py` | deploy_tools | Step 2, the master CI wait on the merge commit. | imported by pipeline.py | `test_land_ci.py` | — |
| `scripts/deploy_tools/promote_lib/ci_contexts.py` | deploy_tools | The CI contexts a promotion requires, read from the checkout, and `promote.py ci-verdict`. | imported by promote.py, reads.py | `test_promote_ci_contexts.py` | — |
| `scripts/dev/ci_failures.py` | dev | Survey CI failures across every attempt of every workflow run in a date range. | imported by repo_guards.py | `test_ci_failures.py` | — |
| `scripts/dev/fanout_lib/ci_reruns.py` | dev | What a fan-out review record says about the CI gate's re-run of failed jobs (#7689). | imported by pipeline_timeline.py | — | — |
| `scripts/dev/fanout_lib/review/ci_resume.py` | dev | The review pipeline's answer to a landing that ended `pr-ci-red` after the batch had ended. | imported by review.py | — | — |
| `scripts/dev/ci_slot_cost.py` | dev | What a CI run cost the runner pool: slot-seconds, queue waits and the pytest legs' setup. | imported by pipeline_timeline.py | `test_ci_slot_cost.py` | — |
| `scripts/deploy_tools/ci_stall.py` | deploy_tools | The two shapes of a pending head whose CI never moves on its own, and the phrases naming them. | imported by _merge_wait_scenarios.py, await_ci.py, stall.py | — | — |
| `scripts/lib/facts/citations.py` | lib | The closed citation grammar for the two fact stores. | imported by _mkdocs_freshness.py, atoms.py, doc_freshness.py, fact_status.py, lint.py, notice.py, pins.py, renames.py, report.py, retirements.py | — | — |
| `scripts/dev/findings_lib/claim.py` | dev | Whether a claim on an issue is still live, decided from the worktree that holds it. | imported by claim_cli.py, milestone_cli.py, new_issue_probe.py, next_cli.py | — | — |
| `scripts/dev/findings_lib/claim_cli.py` | dev | The four claim subcommands: `claim`, `release`, `claims` and `reap`. | imported by command_table.py | `test_findings_claim_cli.py` | — |
| `scripts/dev/fanout_lib/claims.py` | dev | The claims a fan-out takes under the orchestrator's own branch, and the batch specs they cover. | imported by place.py | — | — |
| `scripts/deploy_tools/land_lib/classify.py` | deploy_tools | Steps 1 and 1½: the merge commit, and what this PR reaches -- read BEFORE any wait. | imported by batch_ahead.py, batch_members.py, pipeline.py | `test_land_classify.py` | — |
| `scripts/diagnostics/probe_lib/claude_spend.py` | diagnostics | `probe.py claude-spend` -- Claude Code spend per session kind, desktop coordinators split out. | imported by subcommands.py | `test_probe_claude_spend.py` | — |
| `scripts/dev/fanout_lib/clean.py` | dev | Remove a finished batch's worktree, by lib.worktrees' content check — spec §4. | imported by abandon.py, autoland.py, place.py | `test_fanout_clean.py` | — |
| `scripts/dev/findings_lib/cli.py` | dev | What every `findings.py` subcommand declaration shares: its shape and its common arguments. | imported by claim_cli.py, command_table.py, export_cli.py, history_cli.py, milestone_cli.py, new_issue_probe.py, next_cli.py, register_cli.py, report_cli.py, withhold_cli.py | — | — |
| `scripts/lib/cli_help.py` | lib | The `--help` contract every entry point under `scripts/` answers. | imported by abandon.py, actionlint_dollar_refs.py, affected_tests.py, alert_rules.py, asset_pins.py, autoland.py, await_ci.py, b2_drain.py, b2_extend_retention.py, backlog.py, backprop.py, backups.py, batch_board.py, bootstrap_drill.py, bootstrap_kit.py, build_docs.py, bundle_census.py, ci_contexts.py, ci_failures.py, ci_images.py, ci_slot_cost.py, claims.py, cli.py, cli_parser.py, cluster_pins.py, cluster_vars.py, command_table.py, critical_memory.py, crons.py, decisions.py, deletion_drill.py, doc_values.py, duplicate_blocks.py, duplicate_tests.py, export_grafana_dashboards.py, fact_status.py, fanout.py, fetch_grafana_dashboards.py, findings.py, flux_wait.py, fresh_cluster_drill.py, freshness.py, gate_runner.py, gen_doc_fragments.py, gen_hook_settings.py, gen_host_rules.py, gen_infra_map.py, gen_role_glance.py, grafana_dashboard_uids.py, ha_state_model.py, headroom_probe.py, held_branches.py, homelab_render.py, host_package_cases.py, host_packages.py, host_secrets.py, host_tests.py, hosts.py, jinja_bash_collisions.py, k3s_binary_sum.py, k8s_autodeploy_counts.py, label_worktree.py, land_probe.py, land_replay.py, landing_clear.py, launch_gates.py, longhorn_reap.py, networking.py, new_k8s_service.py, notify.py, options.py, pipeline_timeline.py, place.py, postflight.py, prek_durations.py, promote.py, prune_backups.py, publish_pr.py, purge_hidden_versions.py, pytest_shard.py, recovery_kit.py, refresh_vendored_schemas.py, reject_robot_emoji.py, render_context.py, render_diff_gates.py, render_templates.py, renovate_branch_sweep.py, renovate_extract.py, renovate_rebase.py, repo_guards.py, reset.py, resume.py, review_stats.py, review_unit.py, root_ignored_files.py, runbook_gates.py, scheduled_report.py, scrape_feed.py, scripts.py, secret_rotation.py, secrets.py, seed_volume_backup.py, service_catalog.py, session_milestone.py, shadow_diff.py, size.py, smoke_extract.py, snapshots.py, stale_branches.py, standalone_map.py, state.py, stateful.py, storage_smoke.py, subcommands.py, takeover_census.py, tested_tree.py, tighten_ratchets.py, ui_login.py, validate_ha_config.py, vendor_manifest.py, verify_promotion.py, volume_revert.py, wait.py, wait_probe.py | — | — |
| `scripts/diagnostics/probe_lib/cli_parser.py` | diagnostics | probe.py's top-level parser, the `Subcommand` each probe_lib module declares, and help helpers. | imported by alerts.py, arr.py, b2_ledger.py, builder.py, claude_spend.py, curl_pipeline.py, flux.py, ha.py, health.py, host_unit.py, lander.py, landing_blockers.py, landing_verdicts.py, longhorn.py, metrics.py, monitors.py, pi_plane.py, probe.py, push_rules.py, qbit.py, queue_wait.py, readonly_rbac.py, shed_set.py, stray_claims.py, subcommands.py, takeover.py, uptime_robot.py, usage.py, vip_placement.py | — | — |
| `scripts/lib/cli_registry.py` | lib | A small named-entry registry shared by this repo's CLI dispatchers. | imported by runbook_gates.py, subcommands.py | `test_cli_registry.py` | — |
| `scripts/deploy_tools/land_lib/closing_keywords.py` | deploy_tools | Find the lines of a PR body whose closing keyword is not a deliberate `Closes #N` line. | imported by body_refs.py, closing_refs.py | — | — |
| `scripts/deploy_tools/land_lib/closing_refs.py` | deploy_tools | Close an issue a merged PR names in `closingIssuesReferences` when GitHub left it open. | imported by merge.py, pipeline.py | `test_closing_refs.py` | — |
| `scripts/renderer/renderer_lib/cluster.py` | renderer | Render k8s roles into C1's cluster layout: `DIR/cluster/<tag>/` and its `kustomization.yaml`. | imported by alert_rules.py, cluster_vars.py, cronjob_gate.py, deletion_drill.py, flux_probe.py, fragments_hosts.py, fresh_cluster_drill.py, health_render.py, homelab_render.py, host.py, host_arms.py, host_compose.py, host_manifest.py, host_outputs.py, host_sources.py, host_spec.py, host_specs.py, host_tools.py, host_write.py, images.py, inventory.py, k8s.py, placeholders.py, prepull.py, prune_label.py, render_diff_gates.py, roundtrip.py, route_facts.py, shadow_diff.py, snapshot.py, sops_entries.py, standalone_map.py, stray_claims.py | — | — |
| `scripts/lib/cluster_pin.py` | lib | The forward-only cluster pins, read from whichever role file holds each one at a SHA. | imported by _land_fakes.py, cluster_pins.py, forward_only.py, live_limit.py, pin_gate.py, pin_reads.py, reads.py | — | — |
| `scripts/secrets_mgmt/cluster_vars_check.py` | secrets_mgmt | The assertions of `cluster_vars.py check`, over file text alone (target slice D3). | imported by _cluster_vars_fixture.py, _sops_type_proof.py, cluster_vars.py, host_secrets.py, restart.py, sops_entries.py, stale_copies.py | `test_cluster_vars_check.py` | — |
| `scripts/dev/findings_lib/command_table.py` | dev | The list of findings.py's subcommands, and the parser built from it. | imported by findings.py | — | — |
| `scripts/validate/render_lib/compose.py` | validate | The compose family of `render_templates.py`: each Pi Compose service's compose.yaml.j2. | imported by render_templates.py | `test_render_compose.py` | — |
| `scripts/deploy_tools/land_lib/compose_wait.py` | deploy_tools | H5.3's compose condition for the landing's host wait. | imported by host_wait.py | `test_land_compose_wait.py` | — |
| `scripts/validate/validate_lib/conffile_case.py` | validate | The container case for a line-arm edit in a conffile another package owns. | imported by case_groups.py | `test_conffile_case.py` | — |
| `scripts/dev/fanout_lib/review/conflict_resume.py` | dev | The review pipeline's answer to a landing that ends `merge-conflict`: one resume, then a re-land. | imported by review.py | — | — |
| `scripts/infra_map/constants.py` | infra_map | Constants shared by the infra-map inventory, live, model and render stages. | imported by gen_infra_map.py, inventory.py, live.py, model.py, render.py | — | — |
| `scripts/secrets_mgmt/consumers.py` | secrets_mgmt | Who holds a copy of a secret, measured from the tree. | imported by secret_rotation.py, stale_copies.py | — | — |
| `scripts/lib/container_entry.py` | lib | The parsed form of `k8s/services.yml`'s `containers_list`, built once at the read. | imported by authelia_access.py, catalog_facts.py, context.py, estate.py, host.py, inventory.py, k8s_context.py, networking.py, render_context.py, render_guard.py, service_tier.py, toposort.py, usage.py | `test_container_entry.py` | — |
| `scripts/renderer/renderer_lib/context.py` | renderer | The variables one k8s role's templates render with, built from the git tree alone. | imported by cluster.py, cluster_vars.py, deletion_drill.py, fresh_cluster_drill.py, homelab_render.py, role.py, standalone_map.py | `test_renderer_context.py` | — |
| `scripts/deploy_tools/promote_lib/controller_rollout.py` | deploy_tools | `verify` during a Flux hop: when the controller's own replacement makes a failure provisional. | imported by verify_promotion.py | — | — |
| `scripts/dev/fanout_lib/coordinators.py` | dev | Coordinator projects, and the page for one whose sub-coordinator session is gone. | imported by autoland.py | `test_fanout_coordinators.py` | — |
| `scripts/diagnostics/probe_lib/core.py` | diagnostics | Shared plumbing for probe's subcommands: Home Assistant, secrets, redaction, durations. | imported by alerts.py, arr.py, b2_extend_retention.py, b2_ledger.py, builder.py, claude_spend.py, curl_pipeline.py, ha.py, ha_state_model.py, health.py, health_alerts.py, health_docker.py, host_unit.py, lander.py, longhorn.py, metrics.py, monitor_checks.py, monitors.py, pi_plane.py, postflight.py, probe.py, prune_backups.py, purge_hidden_versions.py, qbit.py, queue_wait.py, readonly_rbac.py, shed_set.py, ui_login.py, uptime_robot.py | — | — |
| `scripts/renderer/renderer_lib/cronjob_gate.py` | renderer | The gate Job in `<tag>-verify`: one run of a CronJob per role revision, copied from it. | imported by _job_census.py, homelab_render.py | `test_renderer_cronjob_gate.py` | — |
| `scripts/renderer/builders/crowdsec.py` | renderer | The CrowdSec log-parsing agent that rides inside an application pod. | imported by authelia's builder | — | — |
| `scripts/diagnostics/probe_lib/curl_pipeline.py` | diagnostics | The streaming half of probe.py: parsed arguments -> curl/openssl stages -> a piped run. | imported by probe.py, subcommands.py | `test_probe_curl_pipeline.py` | — |
| `scripts/deploy_tools/promote_lib/decision.py` | deploy_tools | The `promote` decision `decide` returns, and the half of it that runs once T is chosen. | imported by promote.py | — | — |
| `scripts/dev/fanout_lib/review/delta_confirm.py` | dev | Which findings the delta review leaves standing at the fix head, and which it only repeats. | imported by ci_resume.py, conflict_resume.py, fix_round.py | — | — |
| `scripts/deploy_tools/land_lib/deploy.py` | deploy_tools | Step 4: wait on the promotion that applies this PR, or say why there is nothing to wait on. | imported by pipeline.py | `test_land_deploy.py` | — |
| `scripts/renderer/renderer_lib/derived.py` | renderer | The values the renderer derives from the tree that no role file states. | imported by task_inputs.py | — | — |
| `scripts/deploy_tools/land_lib/detach.py` | deploy_tools | `land.sh --detach`: fork the landing into a logged child, and record where to find it. | imported by _review_fakes.py, autoland.py, brief.py, land.py, land_probe.py, landing_blockers.py, launch.py, notify.py, resume.py, review.py, review_land.py, status.py, tools.py | `test_land_detach.py` | — |
| `scripts/lib/detach_fork.py` | lib | Run work that outlives its caller: `land.sh --detach`, through `land_lib/detach.py`. | imported by autoland.py, detach.py, publish_pr.py | `test_detach_fork.py` | — |
| `scripts/infra_map/diagram.py` | infra_map | The architecture figure: how a request reaches a workload, and on what it runs. | imported by render.py | — | — |
| `scripts/renderer/renderer_lib/dialect.py` | renderer | The Jinja constructs the renderer accepts, and the walk that names a source's constructs. | imported by environment.py | `test_renderer_dialect.py` | — |
| `scripts/renderer/renderer_lib/digest8.py` | renderer | 8-hex-digit digests of JSON values, of a Job's spec and of a ConfigMap's content. | imported by _job_census.py, cronjob_gate.py, digest_job.py, prepull.py, snapshot.py, soak.py | — | — |
| `scripts/renderer/renderer_lib/digest_job.py` | renderer | The plain Job that Flux applies: a script in a ConfigMap, run once under nobody. | imported by crowdsec's builder | — | — |
| `scripts/validate/validate_lib/disarm_case.py` | validate | The container case for H3.8b's recovery disarm, which stops the Pi's recovery timer with no reboot. | imported by case_groups.py | — | — |
| `scripts/lib/doc_freshness.py` | lib | How old a hand-written doc is, and whether the files it names have moved under it. | imported by _mkdocs_freshness.py, freshness.py | `test_doc_freshness.py` | — |
| `scripts/lib/docs_provenance.py` | lib | The provenance banner every generated documentation page opens with. | imported by backlog.py, catalog_render.py, critical_memory.py, crons.py, decisions.py, fragments_deploy.py, freshness.py, gen_doc_fragments.py, gen_infra_map.py, hosts.py, networking.py, scripts.py, secrets.py, service_catalog.py, size.py, state.py | `test_docs_provenance.py` | — |
| `scripts/renderer/renderer_lib/documents.py` | renderer | A rendered manifest's YAML documents, each read into a `K8sObject` beside itself. | imported by alert_rules.py, cronjob_gate.py, fragments_hosts.py, health_render.py, inventory.py, ordering.py, prepull.py, restart.py, route_facts.py, snapshot.py, soak.py, stray_claims.py | `test_renderer_documents.py` | — |
| `scripts/renderer/builders/edge.py` | renderer | The Services, IngressRoutes and caller fences of a role. | imported by airflow's builder | — | — |
| `scripts/validate/validate_lib/engine_case.py` | validate | The container case for the Pi's held Docker engine. | imported by case_groups.py | `test_engine_case.py` | — |
| `scripts/renderer/template_filters/entry_fields.py` | renderer | Filters returning the values a template collects from every `containers_list` entry. | imported by guard_jinja_env.py | — | — |
| `scripts/renderer/renderer_lib/environment.py` | renderer | The strict Jinja environment the renderer renders templates and task expressions in. | imported by _template_scan.py, cluster.py, cronjob_gate.py, host.py, host_sources.py, image_context.py, images.py, payload.py, placeholders.py, prepull.py, prune_label.py, restart.py, role.py, secret_checks.py, shipped_render.py, snapshot.py, standalone_map.py, task_inputs.py | — | — |
| `scripts/lib/estate.py` | lib | The inventory as the docs generators read it: hosts, each host's vars, and its entries. | imported by _catalog_fixtures.py, _dialect_tree.py, bundle_gates.py, catalog_backup.py, cluster.py, compose.py, context.py, core.py, fragments_hosts.py, fragments_storage.py, fresh_cluster_drill.py, gen_doc_fragments.py, gen_host_rules.py, gen_role_glance.py, ha.py, health_gate.py, host.py, host_fixtures.py, host_sources.py, hosts.py, inventory.py, lander.py, namespace.py, networking.py, observability.py, render_context.py, service_catalog.py, service_tiers.py, setup_plane.py, shell.py, soak.py, ui_login.py, var_aliases.py | `test_estate.py` | — |
| `scripts/deploy_tools/runbook_gates_lib/etcd_restore.py` | deploy_tools | Run the stop conditions of `docs/recovery/k3s-etcd-restore.md` in order, exit code naming the first failure. | no `__main__` guard; imported by test_runbook_gates_etcd_restore.py | `test_runbook_gates_etcd_restore.py` | — |
| `scripts/lib/exit_codes.py` | lib | Every exit-code contract this repo's entry points share, named once. | imported by _land_batch_fakes.py, _merge_wait_scenarios.py, alertmanager_api.py, alerts.py, await_ci.py, b2_drain.py, b2_extend_retention.py, backprop.py, backups.py, batch_github.py, batch_state.py, bootstrap_drill.py, bootstrap_kit.py, build_docs.py, builder.py, bundle_census.py, ci.py, ci_contexts.py, ci_failures.py, claim_cli.py, classify.py, cli_help.py, cli_parser.py, cluster_vars.py, core.py, deletion_drill.py, exit_messages.py, fact_status.py, fanout.py, findings.py, flux.py, flux_probe.py, fragments_deploy.py, fresh_cluster_drill.py, gate_runner.py, gen_infra_map.py, handoff.py, headroom_probe.py, health.py, health_backup_targets.py, health_docker.py, health_gate.py, held_branches.py, history_cli.py, homelab_render.py, host_secrets.py, host_unit.py, label_worktree.py, land.py, land_replay.py, lander.py, landing_clear.py, landing_verdicts.py, longhorn_reap.py, merge.py, metrics.py, milestone_cli.py, monitor_checks.py, monitors.py, new_issue_probe.py, notify.py, observability.py, outcome.py, pi_plane.py, place.py, pr_lock.py, probe.py, promote.py, prune.py, prune_backups.py, publish_pr.py, purge_hidden_versions.py, push_rules.py, queue_wait.py, readonly_rbac.py, recovery_kit.py, register_cli.py, reject_robot_emoji.py, renovate_branch_sweep.py, renovate_rebase.py, repo_guards.py, report_cli.py, reset.py, resume.py, review_unit.py, roundtrip.py, runbook_gates.py, scrape_feed.py, scripts.py, secret_rotation.py, seed_volume_backup.py, shadow_diff.py, snapshots.py, stale_branches.py, standalone_map.py, stateful.py, status.py, storage_smoke.py, tag_rule.py, takeover_census.py, tools.py, vendor_manifest.py, verify_promotion.py, vip_placement.py, volume_revert.py, wait.py, wait_probe.py, withhold_cli.py | `test_exit_codes.py` | — |
| `scripts/lib/exit_messages.py` | lib | What an entry point prints about its own exit code, read from `lib.exit_codes.CONTRACTS`. | imported by probe.py | — | — |
| `scripts/dev/findings_lib/export_cli.py` | dev | The `export` subcommand: the whole `claude` register, every state, written as one JSON file. | imported by command_table.py | — | — |
| `scripts/deploy_tools/land_lib/failing_checks.py` | deploy_tools | The required checks that have failed on a head GitHub refused to merge; no wait turns them green. | imported by merge.py | — | — |
| `scripts/lib/fanout_lock.py` | lib | Which worktree locks are a fan-out batch's, and whether another user's batch still runs. | imported by worktrees.py | `test_fanout_lock.py` | — |
| `scripts/deploy_tools/land_lib/sim/figures.py` | deploy_tools | The figures that compare replayed policies over one window, and the check of a replay. | imported by land_replay.py, queue_wait.py | — | — |
| `scripts/dev/fanout_lib/review/fix_round.py` | dev | The fix phase and the delta review that judges it, run once or twice. | imported by review.py | — | — |
| `scripts/validate/validate_lib/fixture_host_case.py` | validate | The fixture host the bootstrap cases build, from `docs/deploy/host-packages.md`, *Adding a host* (H7.15d). | imported by bootstrap_plan.py, scratch_clones.py | `test_fixture_host_case.py` | — |
| `scripts/diagnostics/probe_lib/flux.py` | diagnostics | `probe.py flux [tag...]` — each Flux Kustomization's Ready, applied commit and suspension. | imported by flux_wait.py, subcommands.py | `test_probe_flux.py` | — |
| `scripts/renderer/template_filters/flux_components.py` | renderer | Fits the vendored Flux install to this cluster's workload guards, for the flux role's builder. | imported by flux's builder | — | — |
| `scripts/deploy_tools/flux_host.py` | deploy_tools | The two host-side boundaries `promote.py land-wait` crosses on daniel-box. | imported by wait.py, wait_reads.py | — | — |
| `scripts/renderer/renderer_lib/flux_probe.py` | renderer | The fixture probe: what the pinned flux CLI does with the escapes placeholder mode writes. | imported by shadow_diff.py | — | — |
| `scripts/deploy_tools/promote_lib/flux_status.py` | deploy_tools | The `flux/<name>` commit statuses Flux's notification controller posts, read by name. | imported by storage_rollout.py, supersede.py, verify_promotion.py | — | — |
| `scripts/renderer/renderer_lib/flux_substitution.py` | renderer | Which secret values Flux's substitution would publish changed, judged where the render puts them. | imported by cluster_vars.py, flux_probe.py | — | — |
| `scripts/deploy_tools/forge.py` | deploy_tools | The forge adapter: every GitHub and GHCR call that `promote.py` makes. | imported by _promote_fakes.py, ci_contexts.py, flux_host.py, forward_only.py, land_flux.py, pin_reads.py, promote.py, promote_state.py, prune.py, reads.py, reset.py, stateful.py, superseded.py, tag_rule.py, verify_promotion.py, wait.py, wait_reads.py | — | — |
| `scripts/deploy_tools/forge_registry.py` | deploy_tools | The GHCR half of `forge.py`: the OCI distribution reads `promote.py` makes of ghcr.io. | imported by forge.py | — | — |
| `scripts/deploy_tools/forge_state.py` | deploy_tools | Where `promote` keeps its state on the forge, and how a read of it parses. | imported by _promote_fakes.py, flux.py, forge.py, forge_registry.py, landing_blockers.py, landing_clear.py, pin_gate.py, pin_reads.py, promote_state.py, reads.py, reset.py, verify_promotion.py, wait.py, wait_reads.py | `test_forge_state.py` | — |
| `scripts/deploy_tools/forge_transport.py` | deploy_tools | The HTTP layer under `forge.py`: one request, one response, and reading what came back. | imported by forge.py, forge_registry.py | — | — |
| `scripts/deploy_tools/promote_lib/forward_only.py` | deploy_tools | H1's forward-only rules in `promote.py decide`: the hold without a reset, the gate, the backstop. | imported by decision.py, promote.py, reads.py, verify_promotion.py | `test_promote_forward_only.py` | — |
| `scripts/docs/fragment_readers.py` | docs | The readers behind the doc fragments: the tree, parsed, never imported. | imported by gen_doc_fragments.py, readers.py, rows_hosts.py | — | — |
| `scripts/docs/fragment_renderers.py` | docs | The renderers behind the doc fragments: pure functions from plain values to markdown. | imported by gen_doc_fragments.py | — | — |
| `scripts/docs/fragments_lib/fragments_bridge.py` | docs | Doc fragments for the monitor-bridge pages (docs/monitoring/observability/monitor-bridge-checks.md, docs/monitoring/observability/monitor-bridge-internals.md). | imported by gen_doc_fragments.py | `test_fragments_bridge.py` | — |
| `scripts/docs/fragments_lib/fragments_deploy.py` | docs | Doc fragments for the deploy, landing and issue-claiming pages. | imported by gen_doc_fragments.py | `test_fragments_deploy.py` | — |
| `scripts/docs/fragments_lib/fragments_hosts.py` | docs | Doc fragments for the host, network and per-service pin pages. | imported by gen_doc_fragments.py | `test_fragments_hosts.py` | — |
| `scripts/docs/fragments_lib/fragments_storage.py` | docs | Doc fragments for the Longhorn, snapshot and deadman pages. | imported by gen_doc_fragments.py | `test_fragments_storage.py` | — |
| `scripts/deploy_tools/land_lib/fresh.py` | deploy_tools | `land.sh --fresh`: land from a detached checkout of origin/master made for this run. | imported by _land_fakes.py, classify.py, detach.py, host_tests.py, land.py, pr_lock.py, tools.py, turn.py | `test_land_fresh.py` | — |
| `scripts/lib/function_imports.py` | lib | Whether each entry point's function-local imports execute when the module loads from the root. | no `__main__` guard; imported by test_function_imports.py, test_function_imports_exemptions.py | `test_function_imports.py` | — |
| `scripts/deploy_tools/runbook_gates_lib/gate_runner.py` | deploy_tools | The runner and the shared verdicts behind every runbook `scripts/deploy_tools/runbook_gates.py` runs. | imported by etcd_restore.py, k3s_upgrade.py, longhorn_dr.py, longhorn_upgrade.py, metallb_upgrade.py, pinned_rotation.py | — | — |
| `scripts/lib/gh.py` | lib | One way to run the GitHub CLI from a script, with no prompt and no notifier. | imported by autoland.py, board.py, boundaries.py, ci_failures.py, ci_slot_cost.py, held_branches.py, label_worktree.py, land_replay.py, land_tested_base.py, landing_clear.py, milestone.py, own_surface.py, pipeline_timeline.py, processes.py, promote_state.py, publish_pr.py, push_rules.py, renovate_branch_sweep.py, renovate_rebase.py, scheduled_report.py, session_milestone.py, shard_weight_gate.py, signing.py, sweep_signal.py, tools.py, transport.py | `test_gh.py` | — |
| `scripts/dev/findings_lib/gh_calls.py` | dev | The gh reads and writes `findings.py` makes, and the one place a plan is executed. | imported by autoland.py, backlog.py, claim_cli.py, export_cli.py, findings.py, history_cli.py, milestone_cli.py, new_issue_probe.py, next_cli.py, register_cli.py, report_cli.py, withhold_cli.py | — | — |
| `scripts/lib/gh_rate_limit.py` | lib | How long a `gh` call that GitHub refused for rate limiting waits, and what its caller says. | imported by await_ci.py, ci_failures.py, forge.py, gh_read.py, landing.py, merge.py, processes.py | `test_gh_rate_limit.py` | — |
| `scripts/deploy_tools/land_lib/gh_read.py` | deploy_tools | A read-only `gh` call retried through a transient failure before the landing refuses. | imported by batch.py, batch_ahead.py, closing_refs.py, failing_checks.py, landing.py, merge.py, policy.py, slots.py, stale_base.py, stall.py, stuck_checks.py | — | — |
| `scripts/lib/git.py` | lib | One way to run git from a script, with the repository chosen by ``cwd`` alone. | imported by actionlint_dollar_refs.py, alert_signal.py, autoland.py, await_ci.py, bootstrap_kit.py, branch_adds.py, citations.py, clean.py, cluster_pin.py, cluster_pins.py, cluster_vars.py, coordinators.py, decisions.py, doc_freshness.py, docs_provenance.py, duplicate_tests.py, flux.py, forward_only.py, fresh.py, health_checkout.py, host_packages.py, host_tests.py, host_wait.py, jinja_bash_collisions.py, k3s_binary_sum.py, k8s_roles.py, label_worktree.py, land.py, land_tags.py, lint.py, notice.py, own_checkout.py, pathspec.py, publish_pr.py, push_rules.py, pytest_shard.py, reads.py, record.py, removed.py, renames.py, render_diff_gates.py, render_guard.py, renovate_branch_sweep.py, renovate_extract.py, root_ignored_files.py, rotation_tools.py, scratch_clones.py, secret_differential.py, shard_prebuild.py, shell.py, size.py, soak.py, stale_branches.py, stale_copies.py, table.py, tested_tree.py, tools.py, tracked_paths.py, transport.py, tree_stack.py, units.py, wait_reads.py, worktrees.py | `test_git.py` | — |
| `scripts/secrets_mgmt/git_dates.py` | secrets_mgmt | When each secret's ciphertext last changed, read out of git. | imported by host_secrets.py, secret_registry.py, secret_rotation.py | — | — |
| `scripts/lib/git_testing.py` | lib | Build a throwaway git repository for a test, with the inherited `GIT_*` environment gone. | imported by _scratch_pytest.py | `test_git_testing.py` | — |
| `scripts/dev/fanout_lib/gone_trees.py` | dev | Retire a sweep-stopped batch whose tree is gone and whose issues are all closed. | imported by clean.py | — | — |
| `scripts/renderer/template_filters/grafana_dashboards.py` | renderer | The filter adding the deploy-annotation queries to a provisioned Grafana dashboard. | imported by guard_jinja_env.py | — | — |
| `scripts/diagnostics/grafana_panel_report.py` | diagnostics | Classify what a Grafana dashboard page actually rendered. | no `__main__` guard; imported by test_grafana_panel_report.py, test_ui_smoke_grafana.py | `test_grafana_panel_report.py` | — |
| `scripts/infra_map/groups.py` | infra_map | The functional grouping behind the workload strip under the diagram. | imported by render.py | — | — |
| `scripts/lib/guard_jinja_env.py` | lib | The Jinja environment every render guard uses, carrying the Ansible-dialect filters. | imported by cluster.py, environment.py, host_sources.py, k8s_context.py | `test_guard_jinja_env.py` | — |
| `scripts/diagnostics/probe_lib/ha.py` | diagnostics | Home Assistant: live state, automations, and the read-only WebSocket trace client. | imported by ha_state_model.py, postflight.py, probe.py, subcommands.py | `test_probe_ha.py` | — |
| `scripts/home_assistant/ha_state_checks.py` | home_assistant | Guardrail checks over the HA state model built by `ha_state_model.py`. | imported by ha_state_model.py, validate_ha_config.py | `test_ha_state_checks.py` | — |
| `scripts/home_assistant/ha_state_model.py` | home_assistant | Derived state model for the Home Assistant bedroom control plane. | imported by ha.py, ha_state_checks.py | `test_ha_state_model.py` | — |
| `scripts/diagnostics/probe_lib/ha_ws.py` | diagnostics | The minimal stdlib WebSocket client `ha.ha_trace` reads automation traces through. | imported by ha.py | — | — |
| `scripts/deploy_tools/land_lib/handoff.py` | deploy_tools | Hand a landing to a lander unit, for a user who cannot land a PR itself. | imported by land.py, tools.py | `test_land_handoff.py` | — |
| `scripts/dev/fanout_lib/review/hardened_runs.py` | dev | The git and pytest calls the base check makes, so nothing the agent wrote steers them. | imported by base_check.py | — | — |
| `scripts/dev/fanout_lib/headroom_probe.py` | dev | The `fanout-headroom` source for cc-wait: whether `fanout.py place launch` would place a batch. | no `__main__` guard; imported by test_fanout_headroom_probe.py, test_fanout_ssh_reuse.py | `test_fanout_headroom_probe.py` | — |
| `scripts/diagnostics/probe_lib/health.py` | diagnostics | `probe.py health <svc>` — the post-deploy gate, from a deploy tag to a per-workload verdict. | imported by probe.py, shed_set.py, subcommands.py | `test_probe_health.py` | — |
| `scripts/diagnostics/probe_lib/health_alerts.py` | diagnostics | The alert-plane half of `probe.py health <tag>`: firing alerts and ingress probes. | imported by alerts.py, claude_spend.py, critical_memory.py, health.py, health_backup_targets.py, usage.py | `test_probe_health_alerts.py` | — |
| `scripts/diagnostics/probe_lib/health_backup_targets.py` | diagnostics | The `probe.py health longhorn-backup` verdict: do the BackupTargets read available? | imported by health.py | `test_probe_health_backup_targets.py` | — |
| `scripts/diagnostics/probe_lib/health_checkout.py` | diagnostics | Whether `probe.py health <tag>` runs from a checkout older than the tag's k8s role. | imported by health.py, health_gate.py | `test_probe_health_checkout.py` | — |
| `scripts/diagnostics/probe_lib/health_cronjob.py` | diagnostics | The CronJob half of `probe.py health` — a role with a CronJob and no rollout to gate on. | imported by health.py | — | — |
| `scripts/diagnostics/probe_lib/health_docker.py` | diagnostics | `probe.py health --docker <svc>`, and the direct-address lookups the arr probes need. | imported by arr.py, health.py, postflight.py | — | — |
| `scripts/deploy_tools/land_lib/health_gate.py` | deploy_tools | The health gate a landing ends with: `probe.py health` for every tag a promotion applied. | imported by _land_fakes.py, health_verdict.py, tools.py | — | — |
| `scripts/diagnostics/probe_lib/health_kubectl.py` | diagnostics | The kubectl argv builders `probe.py health` runs its queries through. | imported by health.py | — | — |
| `scripts/diagnostics/probe_lib/health_plumbing.py` | diagnostics | The cluster-plumbing checks `probe.py health` adds for the `coredns` and `longhorn` tags. | imported by health.py | `test_probe_health_plumbing.py` | — |
| `scripts/diagnostics/probe_lib/health_render.py` | diagnostics | What `probe.py health` reads off a role's render, built once per process. | imported by health.py | — | — |
| `scripts/diagnostics/probe_lib/health_rollout.py` | diagnostics | The rollout half of `probe.py health` — a Deployment or DaemonSet's verdict. | imported by health.py, health_alerts.py, health_cronjob.py | — | — |
| `scripts/diagnostics/probe_lib/health_vendored.py` | diagnostics | The workloads a role's vendored files declare, for `probe.py health` and `probe.py shed-set`. | imported by health.py | `test_probe_health_vendored.py` | — |
| `scripts/deploy_tools/land_lib/health_verdict.py` | deploy_tools | Step 6: the health verdict, and the plane a healthy deploy can still leave open. | imported by pipeline.py | `test_land_health_verdict.py` | — |
| `scripts/dev/held_branches.py` | dev | Print the session branches the worktree pruner must not delete in this repo, one per line. | imported by stale_branches.py | `test_held_branches.py` | — |
| `scripts/dev/fanout_lib/review/held_hooks.py` | dev | The project hooks and settings a review pipeline holds from start, outside the worktree. | imported by batch_run.py | — | — |
| `scripts/dev/findings_lib/history_cli.py` | dev | The two history subcommands: `history` searches past findings, `show` prints one. | imported by command_table.py | — | — |
| `scripts/renderer/template_filters/homepage_tiles.py` | renderer | Filters deriving homepage's tile links and widget edges from containers_list. | imported by guard_jinja_env.py | — | — |
| `scripts/dev/backprop_lib/hook_signal.py` | dev | The hook signal: Claude Code hooks that report errors, per hook matcher. | imported by backprop.py | `test_backprop_hook_signal.py` | — |
| `scripts/renderer/renderer_lib/host.py` | renderer | Host and package modes: one host's package, or one shared package, rendered from the git tree. | imported by bootstrap_case.py, engine_case.py, homelab_render.py, host_fixtures.py, node_package_case.py, package_timers.py, secrets_case.py, units.py | — | — |
| `scripts/renderer/renderer_lib/host_arms.py` | renderer | The `activate:` field of a file entry and the `ufw:` key, which feed the reconcile manifest. | imported by host.py, host_manifest.py, host_spec.py | `test_renderer_host_arms.py` | — |
| `scripts/renderer/renderer_lib/host_compose.py` | renderer | The Pi's Compose project in host mode: the include renderer and the inputs hash (H5.2a1). | imported by host.py | — | — |
| `scripts/validate/validate_lib/host_container.py` | validate | A booted test container for the host_packages container cases, driven with `docker exec`. | imported by bootstrap_age_case.py, bootstrap_case.py, bootstrap_kit.py, bootstrap_plan.py, bootstrap_repo_case.py, case_groups.py, conffile_case.py, disarm_case.py, engine_case.py, fixture_host_case.py, host_package_cases.py, node_package_case.py, node_units_case.py, pi_host_seed.py, repos_case.py, scratch_clones.py, secrets_case.py | — | — |
| `scripts/validate/validate_lib/host_fixtures.py` | validate | The packages and the repository the host_packages container cases serve. | imported by bootstrap_kit.py, bootstrap_repo_case.py, conffile_case.py, disarm_case.py, engine_case.py, host_container.py, host_package_cases.py, node_package_case.py, repos_case.py, scratch_clones.py, secrets_case.py | — | — |
| `scripts/renderer/renderer_lib/host_inputs.py` | renderer | `HOST_INPUTS`: every repo path a host render reads (H3, *Steps*, H3.9a item 1). | imported by classify.py | `test_renderer_host_inputs.py` | — |
| `scripts/renderer/renderer_lib/host_manifest.py` | renderer | The manifest `homelab-reconcile` reads, and the three spec keys that feed it. | imported by host.py, host_outputs.py, host_package.py | `test_renderer_host_manifest.py` | — |
| `scripts/lib/host_modules.py` | lib | Puts the host-side module directories on `sys.path`: the one module under `scripts/` that may. | imported by await_ci.py, backups.py, bootstrap_case.py, bootstrap_kit.py, ci_contexts.py, ci_failures.py, ci_stall.py, failing_checks.py, forge.py, gate_runner.py, gh.py, host_arms.py, host_packages.py, k3s_upgrade.py, land_tested_base.py, landing_blockers.py, landing_clear.py, ledger.py, logic.py, longhorn_dr.py, longhorn_upgrade.py, pipeline_timeline.py, promote.py, publish_pr.py, reads.py, records.py, renovate_branch_sweep.py, renovate_rebase.py, reset.py, review_ci.py, shard_weight_gate.py, snapshots.py, stall.py, stuck_checks.py, tested_tree.py, transitions.py, verify_promotion.py, wait.py | `test_host_modules.py` | — |
| `scripts/renderer/renderer_lib/host_outputs.py` | renderer | Secret-bearing files in host mode: declared outputs, compose files and credentials. | imported by host.py, host_compose.py | — | — |
| `scripts/renderer/renderer_lib/host_package.py` | renderer | The `Package` a host or shared package renders to, and the `nfpm.yaml` it writes. | imported by host.py, host_compose.py, host_outputs.py, host_write.py, node_package_case.py | — | — |
| `scripts/deploy_tools/land_lib/host_prometheus.py` | deploy_tools | The host wait's Prometheus transport: one instant query, loopback first, then the ClusterIP. | imported by host_wait.py | — | — |
| `scripts/deploy_tools/land_lib/host_published.py` | deploy_tools | Whether the builder has published a host's package at the merge commit or after it. | imported by host_wait.py | — | — |
| `scripts/diagnostics/probe_lib/host_reader.py` | diagnostics | One read of a host's journal, files and unit state, made in a single process on that host. | imported by builder.py, host_unit.py, lander.py, landing_verdicts.py | `test_probe_host_reader.py` | — |
| `scripts/deploy_tools/land_lib/host_schedule.py` | deploy_tools | The schedule half of the host wait: when a host should have applied a merge. | imported by host_wait.py | — | — |
| `scripts/secrets_mgmt/host_secrets.py` | secrets_mgmt | Per-host SOPS files: `secrets/hosts/<host>.sops.yaml`, each copied from secrets.yml. | imported by stale_copies.py | `test_host_secrets.py` | — |
| `scripts/deploy_tools/land_lib/host_shared.py` | deploy_tools | Which debs of a shared package a merge changes, and whether a host installs one of them. | imported by host_wait.py | `test_land_host_shared.py` | — |
| `scripts/renderer/renderer_lib/host_sources.py` | renderer | Where a host package's files may come from, and the octal mode each installs with. | imported by host.py, host_outputs.py, role_installs.py | — | — |
| `scripts/renderer/renderer_lib/host_spec.py` | renderer | The keys a `package.yml` and a `component.yml` may carry, and the one loader that checks them. | imported by host.py, host_specs.py | — | — |
| `scripts/validate/validate_lib/host_specs.py` | validate | The host package specs the validators read, each parsed once at its load. | imported by asset_pins.py, host_packages.py, package_roots.py, setup_plane.py, shell.py, units.py | `test_host_specs.py` | — |
| `scripts/renderer/renderer_lib/host_tools.py` | renderer | The `tools:` key of a shared package spec: pinned upstream binaries, built once per architecture. | imported by host.py, host_package.py, host_write.py | `test_renderer_host_tools.py` | — |
| `scripts/diagnostics/probe_lib/host_unit.py` | diagnostics | `probe.py unit` — a host unit's run state: its result, last run, next trigger and journal. | imported by subcommands.py | `test_probe_host_unit.py` | — |
| `scripts/deploy_tools/land_lib/host_wait.py` | deploy_tools | The landing's wait on the hosts a merge reaches (H3, *Steps*, H3.9a and H3.9b). | imported by pipeline.py | `test_land_host_wait.py` | — |
| `scripts/renderer/renderer_lib/host_write.py` | renderer | Writing rendered packages to disk: `host.write_packages` and the tree it lays out. | imported by host.py | — | — |
| `scripts/infra_map/html_views.py` | infra_map | The HTML host panels: one row per service, one panel per host. | imported by render.py | — | — |
| `scripts/renderer/builders/image_context.py` | renderer | The context of one image build: the files buildctl reads, each name mapped to its text. | imported by task_inputs.py | — | — |
| `scripts/renderer/renderer_lib/images.py` | renderer | The image contexts a cluster render writes under `DIR/images/` (D5.4a1, C1 *Cluster output*). | imported by homelab_render.py, placeholders.py | `test_renderer_images.py` | — |
| `scripts/renderer/template_filters/ingress_probes.py` | renderer | The filter deriving the ingress probe targets from `containers_list`. | imported by guard_jinja_env.py, health_alerts.py | — | — |
| `scripts/deploy_tools/land_lib/core/invariants.py` | deploy_tools | The invariants of `docs/deploy/landing/landing-architecture.md` that the queue's decisions bear on. | no `__main__` guard; imported by test_land_next_grant.py, test_land_queue_machine.py, test_land_queue_schedule.py | — | — |
| `scripts/infra_map/inventory.py` | infra_map | Declared state: what ``containers_list`` and the role trees say should run. | imported by gen_infra_map.py, model.py | — | — |
| `scripts/lib/inventory_lists.py` | lib | The host list and the Pi's service list, read with no YAML or Jinja import. | imported by _dialect_tree.py, alerts.py, brief.py, builder.py, constants.py, core.py, diagram.py, estate.py, fixture_host_case.py, gen_doc_fragments.py, gen_host_rules.py, health.py, health_docker.py, health_gate.py, host_fixtures.py, host_reader.py, host_unit.py, hosts.py, inventory.py, kubectl.py, landing_blockers.py, landing_verdicts.py, launch_gates.py, lint.py, networking.py, node_package_case.py, pi_plane.py, render_context.py, render_guard.py, service_catalog.py | `test_inventory_lists.py` | — |
| `scripts/lib/invocation_sites.py` | lib | Where a `scripts/...` path can be executed from, read once for two different questions. | imported by script_classify.py | `test_invocation_sites.py` | — |
| `scripts/renderer/builders/isolation.py` | renderer | A role's builder, run in processes of its own that read no secret value (ADR-0046). | imported by role.py | — | — |
| `scripts/dev/findings_lib/issue_model.py` | dev | The finding vocabulary and the pure reads over a gh issue: no gh, no shell, no argv. | imported by _fanout_fakes.py, _findings_fakes.py, _review_fakes.py, autoland.py, backlog.py, board.py, boundaries.py, brief.py, claim.py, claim_cli.py, export_cli.py, findings.py, gh_calls.py, gone_trees.py, history_cli.py, launch_gates.py, milestone.py, milestone_cli.py, new_issue_probe.py, next_cli.py, operator_waits.py, plans.py, register_cli.py, report_cli.py, session_milestone.py, solo_only.py, transport.py, verify.py, withhold_cli.py | — | — |
| `scripts/renderer/renderer_lib/jinja_aliases.py` | renderer | Rule 5's alias clauses: a name that carries a secret key is held to the key's forms. | imported by _template_scan.py, secret_checks.py | — | — |
| `scripts/lib/jinja_comments.py` | lib | Blank a template's `{# … #}` comments so a text reader cannot match inside one. | imported by catalog_backup.py | `test_jinja_comments.py` | — |
| `scripts/renderer/renderer_lib/jinja_filters.py` | renderer | The Ansible-dialect filters and the `search` test, with no ansible-core behind them. | imported by environment.py, guard_jinja_env.py | — | — |
| `scripts/lib/jinja_strings.py` | lib | Find the Jinja templates inside a loaded YAML value. | imported by validate_ha_config.py, var_aliases.py | `test_jinja_strings.py` | — |
| `scripts/renderer/renderer_lib/jinja_uses.py` | renderer | Where each secret key appears in a template's syntax tree, and the forms it passes through. | imported by _template_scan.py, jinja_aliases.py, secret_checks.py, var_aliases.py | — | — |
| `scripts/deploy_tools/land_lib/sim/jobs.py` | deploy_tools | The CI jobs the landing replay counts in flight, from its own runs and the window's Actions runs. | imported by figures.py, land_replay.py, simulator.py | — | — |
| `scripts/lib/json_types.py` | lib | The type of a parsed JSON document, and the narrowing helpers that go with it. | imported by _findings_fakes.py, _land_fakes.py, _land_wait_fakes.py, _renovate.py, _sops_type_proof.py, alert_conventions.py, alert_signal.py, alertmanager_api.py, alerts.py, arr.py, autofix_signal.py, b2_ledger.py, batch_github.py, bootstrap_drill.py, boundaries.py, builder.py, ci_slot_cost.py, closing_refs.py, cluster.py, cluster_vars.py, cluster_vars_check.py, consumers.py, context.py, critical_memory.py, deletion_drill.py, export_cli.py, export_grafana_dashboards.py, failing_checks.py, fetch_grafana_dashboards.py, flux.py, flux_probe.py, flux_wait.py, forge.py, forge_transport.py, fragment_readers.py, fragments_hosts.py, fresh_cluster_drill.py, gen_doc_fragments.py, gh.py, gh_calls.py, git_dates.py, ha.py, ha_state_checks.py, ha_state_model.py, ha_ws.py, health.py, health_alerts.py, health_vendored.py, history_cli.py, host_compose.py, host_packages.py, host_shared.py, hosts.py, images.py, invocation_sites.py, k3s_binary_sum.py, k8s_autodeploy_counts.py, k8s_roles.py, k8s_schema.py, kubectl.py, label_worktree.py, land_replay.py, land_tested_base.py, lander.py, landing.py, landing_blockers.py, live_limit.py, longhorn_upgrade.py, merge.py, metrics.py, milestone.py, milestone_cli.py, monitor_checks.py, monitors.py, next_grant.py, object_loss.py, observability.py, package_roots.py, package_timers.py, pi_plane.py, placeholders.py, policy.py, postflight.py, pr_json.py, publish_pr.py, push_rules.py, readers.py, refresh_vendored_schemas.py, render_diff_gates.py, role_installs.py, rotation_tools.py, roundtrip.py, rows_hosts.py, rows_roles.py, rule_test_parts.py, scheduled_report.py, servarr.py, session_milestone.py, shadow.py, shadow_diff.py, snapshot.py, soak.py, sops_entries.py, stale_base.py, stall.py, state.py, stdlib_only.py, stray_claims.py, stuck_checks.py, suspension.py, sweep_signal.py, takeover.py, takeover_census.py, tested_tree.py, tools.py, triage_signal.py, ui_login.py, uptime_robot.py, usage.py, validate_ha_config.py, vendor_manifest.py, vip_placement.py, yaml_fast.py | `test_json_types.py` | — |
| `scripts/deploy_tools/runbook_gates_lib/k3s_upgrade.py` | deploy_tools | Run the four stop conditions of `docs/recovery/upgrades/k3s-upgrade.md` in order, exit code naming the first failure. | imported by metallb_upgrade.py | `test_runbook_gates_k3s_upgrade.py` | — |
| `scripts/validate/render_lib/k8s.py` | validate | The k8s family of `render_templates.py`: every file the renderer writes for a k8s tag. | imported by render_templates.py | `test_render_k8s.py` | — |
| `scripts/lib/k8s_conditions.py` | lib | A Kubernetes object's `.status.conditions`, read into typed records. | imported by bootstrap_drill.py, deletion_drill.py, flux.py, fresh_cluster_drill.py, health_alerts.py, health_cronjob.py, health_rollout.py, k3s_upgrade.py, k8s_objects.py, kustomizations.py, live.py, longhorn_backup_health_logic.py, longhorn_cron_evidence_logic.py | `test_k8s_conditions.py` | — |
| `scripts/lib/k8s_context.py` | lib | Ansible's variable semantics, reproduced for the k8s manifest render guard. | imported by render_context.py, restart.py | `test_k8s_context.py` | — |
| `scripts/lib/k8s_lookups.py` | lib | The k8s files another k8s role embeds, mapped to the roles that read them. | imported by consumers.py, k8s_role_callers.py | `test_k8s_lookups.py` | — |
| `scripts/validate/validate_lib/k8s_net_rules.py` | validate | The two semantic rules on rendered manifests that no schema can make. | imported by k8s.py | `test_k8s_net_rules.py` | — |
| `scripts/lib/k8s_objects.py` | lib | Typed views of the kubectl objects several readers share. | imported by _reap_entrypoint_harness.py, backups.py, catalog_backup.py, cronjob_gate.py, documents.py, etcd_restore.py, gate_runner.py, health_backup_targets.py, health_rollout.py, k3s_upgrade.py, logic.py, longhorn_cluster.py, longhorn_cluster_state.py, longhorn_dr.py, longhorn_upgrade.py, metallb_upgrade.py, pinned_rotation.py, restart.py, seed_volume_backup.py, snapshots.py, stray_claims.py, volume_revert.py | `test_k8s_objects.py` | — |
| `scripts/lib/k8s_role_callers.py` | lib | Which k8s roles reach another k8s role, read from the live tree: `role_callers`. | imported by classify.py, k8s_roles.py | `test_k8s_role_callers.py` | — |
| `scripts/lib/k8s_roles.py` | lib | Which roles exist under ``k8s/roles/``, and which of them each reader skips. | imported by alert_rules.py, bundle.py, bundle_census.py, catalog_backup.py, catalog_facts.py, cluster.py, cronjob_gate.py, health_render.py, homelab_render.py, images.py, k8s.py, k8s_autodeploy_counts.py, land_flux.py, networking.py, ordering.py, postflight.py, prepull.py, render_diff_gates.py, role.py, service_tiers.py, shed_set.py, snapshot.py, tag_rule.py, targets.py, task_inputs.py | — | — |
| `scripts/validate/validate_lib/k8s_schema.py` | validate | Schema validation for a rendered k8s object: the core OpenAPI check and the vendored CRDs. | imported by k8s.py, policy_cel_types.py | `test_k8s_schema.py` | — |
| `scripts/lib/k8s_yaml.py` | lib | YAML parsing for rendered k8s manifests, and the PVC names they declare and reference. | imported by catalog_backup.py, environment.py, guard_jinja_env.py, k8s.py, shipped_render.py | `test_k8s_yaml.py` | — |
| `scripts/renderer/renderer_lib/key_models.py` | renderer | Pydantic models that name the keys a renderer mapping may carry, and refuse every other key. | imported by cluster.py, host_outputs.py, host_spec.py | — | — |
| `scripts/lib/kubectl.py` | lib | One way to run kubectl from a script, and every call names the cluster it must reach. | imported by _gates_fakes.py, arr.py, b2_ledger.py, cli_parser.py, cluster_dry_run.py, etcd_restore.py, export_grafana_dashboards.py, flux.py, flux_host.py, flux_wait.py, gate_runner.py, gen_infra_map.py, health.py, health_docker.py, health_plumbing.py, k3s_upgrade.py, live.py, longhorn.py, longhorn_cluster.py, longhorn_dr.py, longhorn_upgrade.py, metallb_upgrade.py, operator_kubectl.py, pi_plane.py, pinned_rotation.py, postflight.py, probe.py, promote_state.py, prune_backups.py, qbit.py, readonly_rbac.py, seed_volume_backup.py, state.py, storage_smoke.py, stray_claims.py, takeover.py, usage.py, vip_placement.py, volume_revert.py | `test_kubectl.py` | — |
| `scripts/deploy_tools/kustomizations.py` | deploy_tools | Fields of a Kustomization as `kubectl get -o json` lists it: its origin commit, Ready, edges. | imported by chained_timeout.py, flux.py, verify_promotion.py, wait.py | — | — |
| `scripts/deploy_tools/land_lib/land_flux.py` | deploy_tools | The process boundaries a landing crosses for a tag Flux applies. | imported by _land_fakes.py, tools.py | — | — |
| `scripts/dev/fanout_lib/land_result.py` | dev | How the fan-out reads the result of a landing `land.sh` ran: finished, or parked. | imported by autoland.py, ci_resume.py, conflict_resume.py, resume.py, review.py, review_ci.py, review_land.py, status.py | `test_fanout_land_result.py` | — |
| `scripts/deploy_tools/land_lib/land_status.py` | deploy_tools | `land.sh --status`: every landing's state, its place in the queue, and the turn's locks. | imported by _land_status_fakes.py, land.py | `test_land_status.py` | — |
| `scripts/deploy_tools/land_lib/land_tags.py` | deploy_tools | Derive deploy tags from a merged PR's own file list. | imported by _land_fakes.py, classify.py, precomputed.py, tools.py | `test_land_tags.py` | — |
| `scripts/deploy_tools/land_lib/land_tested_base.py` | deploy_tools | The master commit a head's green `ci.yml` PR run tested it against. | imported by tools.py | — | — |
| `scripts/diagnostics/probe_lib/lander.py` | diagnostics | `probe.py lander` — what the daniel-server batch lander did with each PR, and how it ended. | imported by subcommands.py | `test_probe_lander.py` | — |
| `scripts/dev/fanout_lib/lander_read.py` | dev | The read of the server lander's logs and rulings for the PRs it lands, one call on its host. | imported by status.py | — | — |
| `scripts/deploy_tools/land_lib/landing.py` | deploy_tools | One PR's landing: the state every phase reads and writes, and the ways it ends. | imported by _land_fakes.py, _merge_wait_scenarios.py, _merge_wait_traces.py, batch.py, batch_ahead.py, batch_github.py, batch_members.py, batch_stack.py, ci.py, classify.py, closing_refs.py, deploy.py, failing_checks.py, health_verdict.py, host_wait.py, land.py, lane.py, merge.py, next_grant.py, pin_gate.py, pipeline.py, policy.py, pr_lock.py, promotion.py, slots.py, stale_base.py, stall.py, stuck_checks.py, turn.py | `test_land_landing.py` | — |
| `scripts/deploy_tools/land_lib/core/landing_actions.py` | deploy_tools | What the merge wait's `step` asks for, and the answers it takes, as frozen values. | imported by _merge_wait_traces.py, landing_machine.py, merge.py | — | — |
| `scripts/diagnostics/probe_lib/landing_blockers.py` | diagnostics | `probe.py landing` — what would stop a landing now, and who else is working the repo. | imported by landing_clear.py, subcommands.py, transport.py | — | — |
| `scripts/deploy_tools/land_lib/core/landing_machine.py` | deploy_tools | The merge wait as a pure transition function: `step(LandingState, Observation)`. | imported by _merge_wait_traces.py, merge.py | — | — |
| `scripts/dev/backprop_lib/landing_signal.py` | dev | The landing signal: a non-settled landing verdict that recurs across PRs. | imported by backprop.py | `test_backprop_landing_signal.py` | — |
| `scripts/deploy_tools/land_lib/core/landing_state.py` | deploy_tools | One landing's state through the merge wait, as `landing_machine.step` reads and returns it. | imported by _merge_wait_traces.py, batch_stack.py, handoff.py, land.py, land_status.py, landing_actions.py, landing_machine.py, merge.py, pipeline.py, record_endings.py, records.py, stall.py, transitions.py, turn.py, verdict_map.py | — | — |
| `scripts/diagnostics/probe_lib/landing_verdicts.py` | diagnostics | `probe.py landing-verdicts [<pr>]` — the newest recorded `VERDICT:` line of each landed PR. | imported by landing_signal.py, record_endings.py, subcommands.py | — | — |
| `scripts/deploy_tools/land_lib/lane.py` | deploy_tools | Which lane of the line for the landing turn a landing stands in: bulk or single-task. | imported by batch_members.py, turn.py | `test_land_lane.py` | — |
| `scripts/dev/fanout_lib/launch.py` | dev | Create the worktree, write the brief, start the transient service — spec §3. | imported by batch_run.py, clean.py, place.py, resume.py, review_unit.py | `test_fanout_launch.py` | — |
| `scripts/dev/fanout_lib/launch_gates.py` | dev | The refusals `launch` applies to a batch grouping before it spends an ssh connection. | imported by autoland.py, headroom_probe.py, place.py | `test_fanout_launch_gates.py` | — |
| `scripts/dev/fanout_lib/launch_lock.py` | dev | The lock that lets one `fanout.py place launch` run at a time for a user on a host. | imported by headroom_probe.py, place.py, resume.py | — | — |
| `scripts/deploy_tools/land_lib/ledger.py` | deploy_tools | What the Landings board reads: one logfmt line per landing, from a Ledger of stamps. | imported by fresh.py, land.py, landing.py, records.py | `test_land_ledger.py` | — |
| `scripts/dev/fanout_lib/review/leftovers.py` | dev | File each finding a review left unresolved, and name the issues in the PR body. | imported by review.py | — | — |
| `scripts/deploy_tools/land_lib/line.py` | deploy_tools | The line for the landing turn: the landings that wait for it, each in the order it asked. | imported by _land_batch_fakes.py, _land_status_fakes.py, _merge_wait_scenarios.py, batch.py, batch_members.py, batch_stack.py, land_status.py, next_grant.py, slots.py, transitions.py, turn.py | `test_land_line.py` | — |
| `scripts/lib/facts/lint.py` | lib | Lint for the fact stores: the forms the spec excludes, and the atoms that do not resolve. | imported by fact_status.py, notice.py, repo_guards.py | — | — |
| `scripts/infra_map/live.py` | infra_map | Live state: what the cluster and the Pi report is actually running. | imported by gen_infra_map.py | — | — |
| `scripts/deploy_tools/land_lib/live_limit.py` | deploy_tools | What kind of PR a landing carries, and the quota floor with the GitHub read it needs. | imported by lane.py, slots.py | `test_land_live_limit.py` | — |
| `scripts/backup/longhorn_reap_lib/logic.py` | backup | Pure decision core shared by the two Longhorn reapers behind `longhorn_reap.py`. | imported by backups.py, selection.py, snapshots.py | `test_longhorn_reap_logic.py` | — |
| `scripts/diagnostics/probe_lib/longhorn.py` | diagnostics | Longhorn's B2 backup objects: what the estate holds and what it costs. | imported by b2_ledger.py, subcommands.py | `test_probe_longhorn.py` | — |
| `scripts/lib/longhorn_lib/longhorn_backup_health_logic.py` | lib | Pure decision core for the Longhorn backup-plane heartbeat (longhorn_backup_health.py). | no `__main__` guard; imported by test_longhorn_backup_health.py, test_longhorn_restore_drill_checks.py | — | — |
| `scripts/lib/longhorn_lib/longhorn_backups.py` | lib | Longhorn Backup CRs as records, and the backup group and target names, defined once. | imported by b2_api.py, k3s_upgrade.py, k8s_objects.py, logic.py, longhorn_backup_health_logic.py, longhorn_budget.py, longhorn_cluster.py, longhorn_cluster_state.py, longhorn_dr.py, longhorn_groups.py, longhorn_skipped_volumes_logic.py, longhorn_upgrade.py, prune_backups.py, seed_volume_backup.py, selection.py | `test_longhorn_backups.py` | — |
| `scripts/diagnostics/probe_lib/longhorn_budget.py` | diagnostics | What one Longhorn retention prune costs B2 in Class C transactions, per weekly shard. | imported by longhorn.py | — | — |
| `scripts/diagnostics/probe_lib/longhorn_cluster.py` | diagnostics | The live cluster objects the B2 reports read: Volume, Backup, PV and BackupTarget. | imported by b2_ledger.py, b2_spend.py, longhorn.py | — | — |
| `scripts/lib/longhorn_lib/longhorn_cluster_state.py` | lib | What the backup-health reader reads off the cluster's BackupTargets and RecurringJobs. | no `__main__` guard; imported by test_longhorn_cluster_state.py | `test_longhorn_cluster_state.py` | — |
| `scripts/lib/longhorn_lib/longhorn_cron_evidence_logic.py` | lib | Checks 9 and 10 of the Longhorn backup-plane heartbeat: the trim's and the B2 cron's evidence. | no `__main__` guard; imported by test_longhorn_backup_health_cron_evidence.py | — | — |
| `scripts/deploy_tools/runbook_gates_lib/longhorn_dr.py` | deploy_tools | Run the stop conditions of `docs/recovery/longhorn-disaster-recovery.md` in order, exit code naming the first failure. | no `__main__` guard; imported by test_runbook_gates_longhorn_dr.py | `test_runbook_gates_longhorn_dr.py` | — |
| `scripts/lib/longhorn_lib/longhorn_etcd_s3_logic.py` | lib | Check 12 of the Longhorn backup-plane heartbeat: k3s's native etcd snapshots still reach S3. | no `__main__` guard; imported by test_longhorn_etcd_s3.py | — | — |
| `scripts/renderer/template_filters/longhorn_groups.py` | renderer | Filters rendering the Longhorn RecurringJob group labels from `longhorn_backups`. | imported by guard_jinja_env.py, service_tiers.py | — | — |
| `scripts/renderer/template_filters/longhorn_manager.py` | renderer | Chooses this node's ready longhorn-manager pod, the Longhorn API's address. | imported by snapshots.py, volume_revert.py | — | — |
| `scripts/lib/longhorn_lib/longhorn_restore_drill_stamps.py` | lib | The restore drill's stamps, as the Longhorn backup-plane heartbeat and the other readers read them. | imported by longhorn_upgrade.py, state.py | — | — |
| `scripts/lib/longhorn_lib/longhorn_skipped_volumes_logic.py` | lib | Check 11 of the Longhorn backup-plane heartbeat: weekly volumes a RecurringJob skipped. | no `__main__` guard; imported by test_longhorn_skipped_volumes.py | — | — |
| `scripts/deploy_tools/runbook_gates_lib/longhorn_upgrade.py` | deploy_tools | Run the stop conditions of `docs/recovery/upgrades/longhorn-upgrade.md` in order, exit code naming the first failure. | no `__main__` guard; imported by test_runbook_gates_longhorn_upgrade.py | `test_runbook_gates_longhorn_upgrade.py` | — |
| `scripts/dev/fanout_lib/manifest.py` | dev | The run manifest: ~/.claude/fanout/<run-id>.json, outside every checkout — spec §4. | imported by abandon.py, batch_board.py, batch_holds.py, boundaries.py, clean.py, coordinators.py, gone_trees.py, headroom_probe.py, launch.py, launch_gates.py, notify.py, place.py, resume.py, status.py, status_view.py, transport.py, unit_state.py, wait_probe.py | — | — |
| `scripts/renderer/renderer_lib/manifest_yaml.py` | renderer | Writes a document the renderer built as YAML that Flux and kubectl read back unchanged. | imported by bundle.py, cronjob_gate.py, flux_components.py, flux_probe.py, flux_substitution.py, host_package.py, prepull.py, role.py, roundtrip.py, snapshot.py, soak.py | — | — |
| `scripts/renderer/tests/secret_differential/matrix_adv.py` | renderer | Matrix adv: builders an adversarial review of a relaxed secret-use check showed to leak. | imported by secret_differential.py | — | — |
| `scripts/renderer/tests/secret_differential/matrix_b.py` | renderer | Matrix b: stores of a secret into names, items, slices and attributes, in each scope. | imported by secret_differential.py | — | — |
| `scripts/renderer/tests/secret_differential/matrix_c.py` | renderer | Matrix c: each binder in a class body, crossed with each kind of value it binds. | imported by secret_differential.py | — | — |
| `scripts/renderer/tests/secret_differential/matrix_common.py` | renderer | The role builder that matrices c, e2e, q, wr and z wrap each case's body in. | imported by matrix_c.py, matrix_e2e.py, matrix_q.py, matrix_wr.py, matrix_z.py | — | — |
| `scripts/renderer/tests/secret_differential/matrix_e2e.py` | renderer | Matrix e2e: a secret's characters unpacked or sliced into a holder, then shipped. | imported by secret_differential.py | — | — |
| `scripts/renderer/tests/secret_differential/matrix_l.py` | renderer | Matrix l: a library function's copy of a parameter, by holder, read and landing. | imported by secret_differential.py | — | — |
| `scripts/renderer/tests/secret_differential/matrix_q.py` | renderer | Matrix q: holders of a secret's characters, unpacked, iterated and indexed. | imported by secret_differential.py | — | — |
| `scripts/renderer/tests/secret_differential/matrix_state.py` | renderer | Matrix state: builders that change what their process runs, or fill a name the check loses. | imported by secret_differential.py | — | — |
| `scripts/renderer/tests/secret_differential/matrix_w.py` | renderer | Matrix w: walrus and match-capture binders x sources x where the binder sits. | imported by secret_differential.py | — | — |
| `scripts/renderer/tests/secret_differential/matrix_wr.py` | renderer | Matrix wr: binders x sources x six placements, in a class body and outside one. | imported by secret_differential.py | — | — |
| `scripts/renderer/tests/secret_differential/matrix_x.py` | renderer | Matrix x: holders of text x unpack, slice and iteration targets x contexts, role and library. | imported by secret_differential.py | — | — |
| `scripts/renderer/tests/secret_differential/matrix_y.py` | renderer | Matrix y: stores out of the check's reach, under unrooted chains, attributes and class bodies. | imported by secret_differential.py | — | — |
| `scripts/renderer/tests/secret_differential/matrix_z.py` | renderer | Matrix z: text reaching an unpack through a wrapper, a library parameter or a class body. | imported by secret_differential.py | — | — |
| `scripts/deploy_tools/land_lib/merge.py` | deploy_tools | The merge phase: check the PR here, then merge it directly once its CI is green. | imported by _land_turn_fakes.py, _merge_wait_traces.py, batch.py, batch_members.py, pipeline.py | `test_land_merge.py` | — |
| `scripts/deploy_tools/runbook_gates_lib/metallb_upgrade.py` | deploy_tools | Run the stop conditions of a MetalLB pin bump in order, exit code naming the first failure. | no `__main__` guard; imported by test_runbook_gates_metallb_upgrade.py | `test_runbook_gates_metallb_upgrade.py` | — |
| `scripts/diagnostics/probe_lib/metrics.py` | diagnostics | `probe.py metric` and `probe.py loki-query` -- Prometheus and Loki queries. | imported by alerts.py, subcommands.py, usage.py | — | — |
| `scripts/dev/findings_lib/milestone.py` | dev | The GitHub milestone that groups one piece of focused work by a Claude session. | imported by boundaries.py, claim.py, claim_cli.py, lane.py, milestone_cli.py, new_issue_probe.py, plans.py, register_cli.py, session_milestone.py | `test_findings_milestone.py` | — |
| `scripts/dev/findings_lib/milestone_cli.py` | dev | The `milestone` subcommand: open, show and close a branch's milestone, and fill a backlog. | imported by command_table.py, next_cli.py, register_cli.py | `test_findings_milestone_cli.py` | — |
| `scripts/infra_map/model.py` | infra_map | Reconciliation: overlay live state onto the declared skeleton. | imported by gen_infra_map.py | — | — |
| `scripts/diagnostics/probe_lib/monitor_checks.py` | diagnostics | `probe.py monitors --checks [NAME]` — each monitor-bridge check's live verdict and why. | imported by monitors.py | `test_probe_monitor_checks.py` | — |
| `scripts/diagnostics/probe_lib/monitors.py` | diagnostics | `probe.py monitors` -- what is down, read from the alert plane. | imported by subcommands.py | `test_probe_monitors.py` | — |
| `scripts/renderer/renderer_lib/namespace.py` | renderer | The shared kind `homelab-namespace`: the `homelab` Namespace and its LimitRange (D5 step 30). | imported by bundle.py, fresh_cluster_drill.py, ordering.py | — | — |
| `scripts/dev/findings_lib/new_issue_probe.py` | dev | The `findings` source for cc-wait: whether the register gained a free issue since a baseline. | imported by command_table.py | `test_findings_new_issue_probe.py` | — |
| `scripts/dev/findings_lib/next_cli.py` | dev | The `next` subcommand: the issues a session may pick up, and a count of what it withholds. | imported by command_table.py | — | — |
| `scripts/deploy_tools/land_lib/next_grant.py` | deploy_tools | What the `next` grant reads and writes beside the line: the holder's tip and the jobs in flight. | imported by _land_fakes.py, batch.py, batch_ahead.py, batch_stack.py, land_status.py | `test_land_next_grant.py` | — |
| `scripts/validate/validate_lib/node_package_case.py` | validate | The container case that installs each cluster node's real package and reads `systemctl --failed`. | imported by case_groups.py | `test_node_package_case.py` | — |
| `scripts/validate/validate_lib/node_units_case.py` | validate | The container case for the cluster nodes' units that lean on an Ubuntu release's packages. | imported by case_groups.py | `test_node_units_case.py` | — |
| `scripts/lib/facts/notice.py` | lib | The facts diff notice: each instruction-file section citing an atom that a diff moved. | imported by fact_status.py, repo_guards.py | — | — |
| `scripts/validate/notification_renders.py` | validate | Hold the Alertmanager notification template to the text it must render. | imported by alert_rules.py | — | — |
| `scripts/dev/fanout_lib/notify.py` | dev | Page the operator when a fan-out batch's unit stops on any state but `done`. | imported by coordinators.py, launch.py | `test_fanout_notify.py` | — |
| `scripts/deploy_tools/object_loss.py` | deploy_tools | `promote.py decide`'s object-loss check: a candidate may lose an object only on purpose. | imported by promote.py, render_diff_gates.py, tag_rule.py | — | — |
| `scripts/lib/obs_api.py` | lib | The Prometheus and Loki query client every caller shares: URL builders, window, transport. | imported by autofix_signal.py, b2_ledger.py, builder.py, claude_spend.py, curl_pipeline.py, fetch_grafana_dashboards.py, health_alerts.py, land_replay.py, metrics.py, monitor_checks.py, monitors.py, pi_plane.py, postflight.py, queue_wait.py | `test_obs_api.py` | — |
| `scripts/lib/observability.py` | lib | The host-side Prometheus and Loki client: endpoints, the curl read and the JSON parse. | imported by alert_signal.py, alertmanager_api.py, alerts.py, arr.py, autofix_signal.py, b2_api.py, b2_extend_retention.py, b2_ledger.py, builder.py, claude_spend.py, core.py, critical_memory.py, curl_pipeline.py, fetch_grafana_dashboards.py, ha.py, ha_ws.py, health.py, health_alerts.py, health_backup_targets.py, health_docker.py, health_plumbing.py, host_reader.py, host_unit.py, land_replay.py, landing_verdicts.py, longhorn_cluster.py, metrics.py, monitor_checks.py, monitors.py, pi_plane.py, postflight.py, probe.py, purge_hidden_versions.py, queue_wait.py, record_endings.py, stray_claims.py, takeover.py, triage_signal.py, uptime_robot.py, usage.py | — | — |
| `scripts/validate/validate_lib/ok_lines.py` | validate | The per-template `[ok]` line every template validator prints, kept behind `-v` (#4448). | imported by render_templates.py | — | — |
| `scripts/dev/fanout_lib/operator_hold.py` | dev | Whether a fan-out PR waits on an operator ruling, the one check every landing path asks. | imported by operator_waits.py, own_surface.py, review_ci.py | `test_fanout_operator_hold.py` | — |
| `scripts/lib/operator_kubectl.py` | lib | The kubectl an operator-run script calls, with its reads and writes split by kubeconfig. | imported by prune_backups.py, seed_volume_backup.py, storage_smoke.py, volume_revert.py | `test_operator_kubectl.py` | — |
| `scripts/dev/fanout_lib/operator_waits.py` | dev | The textfile gauge of fan-out work that waits on a person, written by each lander pass. | imported by autoland.py, pipeline_timeline.py, status.py | `test_fanout_operator_waits.py` | — |
| `scripts/deploy_tools/land_lib/options.py` | deploy_tools | Everything the command line sets, plus the budgets a test shortens. | imported by _land_fakes.py, fresh.py, handoff.py, land.py, landing.py, simulator.py | `test_land_options.py` | — |
| `scripts/renderer/renderer_lib/ordering.py` | renderer | The generated `dependsOn` of the bundle's Kustomizations (D4.2). | imported by bundle.py, bundle_census.py, cluster.py, homelab_render.py, render_diff_gates.py, soak.py | — | — |
| `scripts/deploy_tools/land_lib/outcome.py` | deploy_tools | The words a landing ends with: the verdict set, the cause set, the Outcome, and say(). | imported by _merge_wait_traces.py, batch.py, batch_ahead.py, batch_github.py, batch_members.py, batch_stack.py, ci.py, classify.py, closing_refs.py, compose_wait.py, deploy.py, gh_read.py, handoff.py, health_verdict.py, host_published.py, host_wait.py, land.py, land_probe.py, land_result.py, land_status.py, landing.py, landing_signal.py, lane.py, ledger.py, merge.py, next_grant.py, pin_gate.py, pipeline.py, pipeline_timeline.py, policy.py, pr_lock.py, promotion.py, record_endings.py, review_land.py, slots.py, stale_base.py, stall.py, transitions.py, turn.py, verdict_map.py | `test_land_outcome.py` | — |
| `scripts/deploy_tools/land_lib/own_checkout.py` | deploy_tools | Which of the landing's own modules lag master, read from the checkout land.py runs in. | imported by classify.py, tools.py | `test_land_own_checkout.py` | — |
| `scripts/dev/fanout_lib/own_surface.py` | dev | Which daniel-server batch PRs an unattended landing leaves for a person. | imported by autoland.py, review_ci.py | — | — |
| `scripts/validate/validate_lib/package_roots.py` | validate | The two scans of the `host_packages` job that read rendered package roots (H4.1c). | imported by host_packages.py | `test_package_roots.py` | — |
| `scripts/docs/catalog_lib/package_timers.py` | docs | The timers the host packages ship, read from each package as the renderer builds it. | imported by crons.py, state.py | `test_package_timers.py` | — |
| `scripts/lib/path_kinds.py` | lib | Which changed paths are documentation or test-suite material that no host receives. | imported by branch_adds.py, classify.py, cluster_pins.py, deploy.py, live_limit.py | `test_path_kinds.py` | — |
| `scripts/dev/affected_lib/pathspec.py` | dev | Which tracked paths a git command that read the index could have listed. | imported by record.py, table.py | — | — |
| `scripts/renderer/builders/payload.py` | renderer | A text payload a builder embeds: a config file or a script the role keeps as text. | imported by airflow's builder | — | — |
| `scripts/dev/findings_lib/peer_trees.py` | dev | The worktrees the other host's checkout registers, read over ssh. | imported by boundaries.py | `test_findings_peer_trees.py` | — |
| `scripts/validate/validate_lib/pi_host_seed.py` | validate | Host state the real Pi has and the systemd test container lacks (H7.27, H7.25). | imported by node_package_case.py, secrets_case.py | `test_pi_host_seed.py` | — |
| `scripts/diagnostics/probe_lib/pi_plane.py` | diagnostics | `probe.py targets [--pi]` and `probe.py pi containers` — scrape targets and daniel-pi triage. | imported by alerts.py, subcommands.py | `test_probe_pi_plane.py` | — |
| `scripts/deploy_tools/land_lib/pin_gate.py` | deploy_tools | The pin gate: what `land.sh` checks before it merges a forward-only pin bump (H1.1g). | imported by k3s_upgrade.py, land.py, merge.py, slots.py | `test_land_pin_gate.py` | — |
| `scripts/deploy_tools/land_lib/pin_reads.py` | deploy_tools | The process boundaries the pin gate crosses (`pin_gate.py`), one `PinReads` field each. | imported by _land_fakes.py, k3s_upgrade.py, land_flux.py, pin_gate.py | — | — |
| `scripts/deploy_tools/runbook_gates_lib/pinned_rotation.py` | deploy_tools | Run the stop conditions of the pinned-secret procedure in `docs/deploy/secret-rotation.md`, exit code naming the first failure. | no `__main__` guard; imported by test_runbook_gates_pinned_rotation.py | `test_runbook_gates_pinned_rotation.py` | — |
| `scripts/lib/facts/pins.py` | lib | The YAML keys whose value Renovate rewrites, from ``renovate.json`` and its built-in managers. | imported by lint.py | — | — |
| `scripts/deploy_tools/land_lib/pipeline.py` | deploy_tools | The phase order, the step headers, and nothing else. | imported by land.py | `test_land_pipeline.py` | — |
| `scripts/dev/fanout_lib/place.py` | dev | Place issue-fanout batches on the session host with the most memory headroom. | imported by headroom_probe.py, wait_probe.py | — | [0, 1, 3, 4, 5, 6, 7, 8, 64, 75](#scriptsdevfanoutlibplacepy) |
| `scripts/renderer/renderer_lib/placeholders.py` | renderer | Placeholder mode: each secret reference renders as Flux's `${<key>}` (target slice R2). | imported by bundle_gates.py, cluster_vars.py, deletion_drill.py, flux_probe.py, flux_substitution.py, fresh_cluster_drill.py, homelab_render.py, host.py, host_compose.py, host_outputs.py, restart.py, roundtrip.py, secret_checks.py, shadow_diff.py, sops_entries.py, standalone_map.py | `test_renderer_placeholders.py` | — |
| `scripts/dev/fanout_lib/placement.py` | dev | Pure placement over (host, cap, current, live_agents). | imported by headroom_probe.py, launch.py, launch_gates.py, place.py, transport.py | `test_fanout_placement.py` | — |
| `scripts/lib/plain_scalar.py` | lib | Whether a secret value survives Flux's substitution as the same string (target slice R2). | imported by cluster_vars.py, flux_probe.py | `test_plain_scalar.py` | — |
| `scripts/dev/findings_lib/plans.py` | dev | What `findings.py` decides to do, as gh argv nobody has run yet. | imported by claim_cli.py, milestone_cli.py, register_cli.py, report_cli.py, withhold_cli.py | — | — |
| `scripts/deploy_tools/land_lib/policy.py` | deploy_tools | The landing policy a lander unit sets for an agent's PRs, checked before any merge call. | imported by merge.py, stale_base.py | `test_land_policy.py` | — |
| `scripts/validate/validate_lib/policy_cel_types.py` | validate | Type-check a ValidatingAdmissionPolicy's `object` comparisons against the vendored schemas. | imported by k8s.py | `test_policy_cel_types.py` | — |
| `scripts/deploy_tools/land_lib/pr_json.py` | deploy_tools | The fields the lander reads from a PR's JSON, typed once where `gh_json` returns them. | imported by _land_batch_fakes.py, _land_fakes.py, closing_refs.py, landing.py, merge.py, policy.py, publish_pr.py, stale_base.py | `test_land_pr_json.py` | — |
| `scripts/deploy_tools/land_lib/pr_lock.py` | deploy_tools | The PR lock: one live landing of a PR at a time, across both hosts and every user. | imported by _land_turn_fakes.py, land.py, merge.py | — | — |
| `scripts/dev/findings_lib/precomputed.py` | dev | What a session working an issue would otherwise rediscover: the deploy plane and the tests. | imported by brief.py, history_cli.py | `test_findings_precomputed.py` | — |
| `scripts/renderer/renderer_lib/prepull.py` | renderer | The `<tag>-prepull` directory: Jobs that pull a role's images onto its node before `<tag>` applies. | imported by _job_census.py, homelab_render.py | `test_renderer_prepull.py` | — |
| `scripts/lib/proc_testing.py` | lib | Launch a subprocess from a test, and build the fake binaries it finds on `PATH`. | imported by _cluster_vars_fixture.py, _reap_entrypoint_harness.py, _render_audit.py, _scratch_pytest.py | `test_proc_testing.py` | — |
| `scripts/dev/fanout_lib/review/processes.py` | dev | The review pipeline's process boundary, and the reap that ends a test run it starts. | imported by base_check.py, batch_run.py, hardened_runs.py, review.py, review_ci.py, review_land.py | — | — |
| `scripts/lib/progress.py` | lib | Progress lines for a polling loop and a listing, kept short for an agent to read. | imported by alerts.py, batch.py, case_groups.py, claim_cli.py, fact_status.py, host_wait.py, next_cli.py, register.py, register_cli.py, slots.py, status_view.py, turn.py, wait.py | `test_progress.py` | — |
| `scripts/lib/prom_duration.py` | lib | Prometheus durations such as `90s` or `1h30m`, in seconds. Stdlib only: probe_lib reaches it. | imported by alert_conventions.py, core.py, metrics.py, rule_test_parts.py, soak.py | `test_prom_duration.py` | — |
| `scripts/diagnostics/probe_lib/promote_state.py` | diagnostics | `probe.py landing`'s promotion lines: both holds, `prod` and `last-good`, then suspensions. | imported by landing_blockers.py, landing_clear.py | — | — |
| `scripts/deploy_tools/land_lib/promotion.py` | deploy_tools | Step 5's wait: a k8s tag lands through `promote` and Flux. | imported by deploy.py, health_verdict.py | `test_land_promotion.py` | — |
| `scripts/deploy_tools/promotion_window.py` | deploy_tools | The weekly reboot's no-promotion window, and VERIFY_CAP_S, the verify cap that bounds it. | imported by chained_timeout.py, reads.py, reboot_window.py, tools.py, wait_reads.py | — | — |
| `scripts/dev/fanout_lib/prompt_tool.py` | dev | The flags that let a headless batch's permission prompts reach claude-guard's allow rules. | imported by batch_run.py, launch.py | `test_fanout_prompt_tool.py` | — |
| `scripts/deploy_tools/promote_lib/prune.py` | deploy_tools | `promote.py prune`: delete the artifact versions no promotion or rollback can reach. | imported by ci_contexts.py, decision.py, forward_only.py, object_loss.py, pin_reads.py, promote.py, reads.py, reboot_window.py, render_diff_gates.py, reset.py, stateful.py, tag_rule.py | `test_promote_prune.py` | — |
| `scripts/renderer/renderer_lib/prune_label.py` | renderer | The prune exemption: `kustomize.toolkit.fluxcd.io/prune: disabled` on claims and Namespaces (D5.1a2). | imported by deletion_drill.py, homelab_render.py | `test_renderer_prune_label.py` | — |
| `scripts/diagnostics/probe_lib/push_rules.py` | diagnostics | `probe.py push-rules <branch>` — which GitHub ruleset a push of HEAD to a branch meets, and why. | imported by subcommands.py | `test_probe_push_rules.py` | — |
| `scripts/renderer/template_filters/py_table.py` | renderer | The filter reading a table of constructor calls out of a Python module's source. | imported by fragments_bridge.py, monitor_checks.py | — | — |
| `scripts/diagnostics/probe_lib/qbit.py` | diagnostics | `probe.py qbit <api-path>` — read-only qBittorrent WebUI API GETs, authenticated by API key. | imported by subcommands.py | `test_probe_qbit.py` | — |
| `scripts/deploy_tools/land_lib/core/queue_machine.py` | deploy_tools | Who takes the landing turn, which drafts its holder stacks, and when a PR may merge. | imported by batch_ahead.py, batch_members.py, jobs.py, land_status.py, next_grant.py, simulator.py, slots.py, turn.py | `test_land_queue_machine.py` | — |
| `scripts/deploy_tools/land_lib/core/queue_state.py` | deploy_tools | The queue for the landing turn, as one landing reads it, and what `schedule` answers. | imported by _land_batch_fakes.py, batch.py, batch_ahead.py, batch_members.py, invariants.py, land_status.py, lane.py, line.py, live_limit.py, queue_machine.py, records.py, simulator.py, slots.py, transitions.py, turn.py | — | — |
| `scripts/diagnostics/probe_lib/queue_wait.py` | diagnostics | The `queue-wait` report: one UTC day's landings against #9667's bar, read from the Landings ledger. | imported by subcommands.py | `test_probe_queue_wait.py` | — |
| `scripts/docs/doc_values_lib/readers.py` | docs | The row type `doc_values.py` checks, and the readers its rows are built from. | imported by doc_values.py, rows_hosts.py, rows_roles.py | `test_doc_values_readers.py` | — |
| `scripts/diagnostics/probe_lib/readonly_rbac.py` | diagnostics | `probe.py readonly-rbac` — is the read-only ServiceAccount still read-only? | imported by subcommands.py | `test_probe_readonly_rbac.py` | — |
| `scripts/deploy_tools/promote_lib/reads.py` | deploy_tools | Every fact `promote.py decide` reads, as `Reads`, and the live reads against the forge and git. | imported by decision.py, promote.py, reset.py, supersede.py | — | — |
| `scripts/deploy_tools/promote_lib/reboot_window.py` | deploy_tools | The weekly reboot's schedule, read from the checkout, and `decide`'s deferral inside its window. | imported by _promote_fakes.py, decision.py, reads.py, tools.py, wait.py, wait_reads.py | `test_promote_reboot_window.py` | — |
| `scripts/dev/affected_lib/record.py` | dev | Run one test module under `strace` and reduce what it touched to a table row. | imported by affected_tests.py | `test_affected_record.py` | — |
| `scripts/deploy_tools/land_lib/record_endings.py` | deploy_tools | The live state records that a host's verdict log shows have ended, for `land.sh --status`. | imported by land_status.py | — | — |
| `scripts/deploy_tools/land_lib/sim/records.py` | deploy_tools | The landings of a window, as their transition records hold them, for the replay simulator. | imported by figures.py, jobs.py, land_replay.py, queue_wait.py, simulator.py | — | — |
| `scripts/dev/backprop_lib/register.py` | dev | The findings register as `backprop.py` sees it: gaps, the decision table, and the writes. | imported by alert_signal.py, autofix_signal.py, backprop.py, hook_signal.py, landing_signal.py, sweep_signal.py, triage_signal.py | `test_backprop_register.py` | — |
| `scripts/dev/findings_lib/register_cli.py` | dev | The subcommands that read or repair the whole register: `list`, `verify`, `sync-labels`, `sync-board`. | imported by command_table.py | — | — |
| `scripts/secrets_mgmt/secrets_lib/registry_model.py` | secrets_mgmt | The secret rotation registry as typed rows, parsed once where the file is read. | imported by _rotation_fakes.py, git_dates.py, pinned_rotation.py, rotation_tools.py, secret_registry.py, secret_rotation.py | — | — |
| `scripts/lib/facts/removed.py` | lib | Identifier-shaped tokens a range of commits removed, and whether the tree still holds them. | imported by lint.py, renames.py | — | — |
| `scripts/lib/removes_object.py` | lib | The `Removes-Object:` line: a commit's declaration that it removes a cluster object on purpose. | imported by merge.py, reads.py, render_diff_gates.py | — | — |
| `scripts/lib/facts/renames.py` | lib | Rewrite the references a rename left behind, where the removed-name rules look for them. | imported by fact_status.py | — | — |
| `scripts/infra_map/render.py` | infra_map | Rendering: turn the reconciled model into one self-contained HTML page. | imported by gen_infra_map.py | — | — |
| `scripts/lib/render_context.py` | lib | The variable context a role template renders with, in Ansible's precedence. | imported by alert_rules.py, compose.py, context.py, host.py, setup_plane.py, shell.py, units.py | `test_render_context.py` | — |
| `scripts/lib/render_guard.py` | lib | Shared helpers for the render-guard scripts and other Ansible-inventory readers. | imported by catalog_backup.py, cluster.py, compose.py, context.py, environment.py, estate.py, gen_role_glance.py, guard_jinja_env.py, health_gate.py, host.py, host_fixtures.py, inventory.py, k8s.py, k8s_context.py, k8s_roles.py, land_tags.py, readers.py, render_context.py, render_diff_gates.py, restart.py, setup_plane.py, shed_set.py, shell.py, shipped_render.py, targets.py, units.py | `test_render_guard.py` | — |
| `scripts/lib/renovate_annotations.py` | lib | The `# renovate:` annotations in the roles' defaults, read the way Renovate reads them. | imported by asset_pins.py, renovate_extract.py | `test_renovate_annotations.py` | — |
| `scripts/dev/renovate_branch_sweep.py` | dev | Census the `renovate/*` branches no open PR and no Dependency Dashboard entry speaks for. | imported by stale_branches.py | `test_renovate_branch_sweep.py` | [0, 2, 64](#scriptsdevrenovatebranchsweeppy) |
| `scripts/lib/repo_paths.py` | lib | The repo path anchors a script under ``scripts/`` reads the tree through. | imported by _bootstrap_eval.py, _inventory_path_rules.py, _job_census.py, _land_wait_fakes.py, _render_audit.py, _render_helper_rules.py, _renovate.py, _template_scan.py, actionlint_dollar_refs.py, affected_tests.py, alert_conventions.py, alert_rules.py, asset_pins.py, bootstrap_case.py, bootstrap_kit.py, bootstrap_plan.py, boundaries.py, build_docs.py, builder.py, bundle.py, bundle_census.py, bundle_gates.py, catalog_backup.py, catalog_model.py, ci_failures.py, cluster.py, cluster_pin.py, cluster_pins.py, cluster_vars.py, compose.py, constants.py, context.py, coordinators.py, core.py, critical_memory.py, cronjob_gate.py, crons.py, decisions.py, deletion_drill.py, doc_values.py, docs_provenance.py, duplicate_tests.py, estate.py, fact_status.py, fragment_readers.py, fragments_bridge.py, fragments_deploy.py, fragments_hosts.py, fragments_storage.py, fresh_cluster_drill.py, freshness.py, function_imports.py, gen_doc_fragments.py, gen_hook_settings.py, gen_host_rules.py, gen_role_glance.py, grafana_dashboard_uids.py, ha.py, health.py, health_checkout.py, health_gate.py, health_render.py, held_branches.py, homelab_render.py, host.py, host_fixtures.py, host_modules.py, host_prometheus.py, host_secrets.py, host_wait.py, hosts.py, images.py, inventory.py, inventory_lists.py, invocation_sites.py, isolation.py, jinja_bash_collisions.py, jinja_uses.py, k3s_binary_sum.py, k8s.py, k8s_autodeploy_counts.py, k8s_lookups.py, k8s_role_callers.py, k8s_roles.py, k8s_schema.py, land_tags.py, lander.py, landing_blockers.py, longhorn_upgrade.py, monitor_checks.py, networking.py, new_k8s_service.py, node_units_case.py, notification_renders.py, observability.py, options.py, ordering.py, pi_plane.py, pinned_rotation.py, placeholders.py, precomputed.py, prepull.py, promote.py, pytest_shard.py, reboot_window.py, recovery_kit.py, refresh_vendored_schemas.py, render_context.py, render_diff_gates.py, render_guard.py, renovate_branch_sweep.py, renovate_extract.py, repo_guards.py, report.py, restart.py, retirements.py, role.py, role_files.py, role_installs.py, root_ignored_files.py, roundtrip.py, route_facts.py, scheduled_report.py, scratch_clones.py, script_classify.py, scripts.py, secret_checks.py, secret_differential.py, secrets.py, service_catalog.py, setup_plane.py, shadow_diff.py, shard_prebuild.py, shard_weight_gate.py, shell.py, size.py, snapshot.py, soak.py, sops_io.py, source.py, stale_branches.py, state.py, stateful.py, stdlib_only.py, tag_rule.py, takeover.py, target.py, targets.py, task_inputs.py, tighten_ratchets.py, tools.py, toposort.py, units.py, uptime_robot.py, validate_ha_config.py, var_aliases.py, vendor_manifest.py, wait_reads.py, worktrees.py | — | — |
| `scripts/lib/facts/report.py` | lib | ``fact_status.py report``: the docs' load, read from git and the log. | imported by fact_status.py | — | — |
| `scripts/dev/findings_lib/report_cli.py` | dev | The subcommands that file and record on a finding: `open`, `touch`, `comment`, `remedy`, `close`. | imported by command_table.py | — | — |
| `scripts/validate/validate_lib/repos_case.py` | validate | The container case for dpkg taking over the apt sources and keys the roles wrote (H7.24a). | imported by case_groups.py | `test_repos_case.py` | — |
| `scripts/deploy_tools/promote_lib/reset.py` | deploy_tools | `promote.py reset-check`: whether a `reset_to_last_good` dispatch moves `prod` back. | imported by promote.py | `test_promote_reset.py` | — |
| `scripts/renderer/renderer_lib/restart.py` | renderer | `checksum/restart`: the pod annotation that rolls a flux-owned workload (target slice D3.3c). | imported by cronjob_gate.py, homelab_render.py, prune_label.py | `test_renderer_restart.py` | — |
| `scripts/dev/fanout_lib/resume.py` | dev | Decide whether a finished batch is resumed for its last landing: `fanout.py place resume`. | imported by place.py | `test_fanout_resume.py` | — |
| `scripts/lib/facts/retirements.py` | lib | Retirement manifests: the names a multi-PR migration retires, and what still names them. | imported by repo_guards.py | — | — |
| `scripts/dev/fanout_lib/review/review.py` | dev | The review pipeline a `launch --review` batch runs in place of a single `claude -p`. | imported by _review_fakes.py, api.py | `test_fanout_review.py` | — |
| `scripts/dev/fanout_lib/review/review_ci.py` | dev | The review pipeline's answer to a red CI run: one resume of the implementer, on both hosts. | imported by ci_resume.py, conflict_resume.py, review.py | `test_fanout_review_ci.py` | — |
| `scripts/dev/fanout_lib/review/review_land.py` | dev | The review pipeline's landing: `land.sh` run by the pipeline, the model resumed only on need. | imported by api.py, ci_resume.py, conflict_resume.py, review.py, review_ci.py, review_prompts.py | `test_fanout_review_land.py` | — |
| `scripts/dev/fanout_lib/review/review_prompts.py` | dev | What the review pipeline asks each phase it resumes or starts, and the reviewer's schema. | imported by batch_run.py, body_refs.py, ci_resume.py, conflict_resume.py, fix_round.py, review.py, review_ci.py | — | — |
| `scripts/dev/fanout_lib/review/review_record.py` | dev | What one `--review` batch records: its phases, the findings, and the PR comment built from them. | imported by api.py, batch_run.py, ci_resume.py, conflict_resume.py, fix_round.py, leftovers.py, review.py, review_ci.py | — | — |
| `scripts/dev/fanout_lib/review_stats.py` | dev | Sum the fan-out review records into what the review costs and what it finds. | no `__main__` guard; imported by test_fanout_review_stats.py | `test_fanout_review_stats.py` | — |
| `scripts/dev/fanout_lib/review_unit.py` | dev | Run a `launch --review` fan-out batch: implement, review, fix, then land. | no `__main__` guard; imported by test_fanout_effort.py, test_fanout_review.py, test_fanout_review_ci_resume.py, test_fanout_review_conflict.py, test_stdlib_only.py | — | — |
| `scripts/renderer/builders/role.py` | renderer | A role's builder: the Python file that returns the role's manifests (ADR-0046). | imported by cluster.py, crowdsec.py, digest_job.py, edge.py, flux_components.py, payload.py, route_copies.py, route_facts.py, servarr.py, wireguard.py, workload.py | — | — |
| `scripts/lib/role_files.py` | lib | The paths a template passes to `lookup`, named from its role rather than from the tree's root. | imported by digest_job.py, payload.py, render_guard.py, route_copies.py, servarr.py | `test_role_files.py` | — |
| `scripts/lib/role_installs.py` | lib | Where a host installs each role script, and which of them a host runs `--no-project`. | imported by stdlib_only.py | — | — |
| `scripts/renderer/template_filters/role_label.py` | renderer | The label `homelab/role: <service>` on every object a role renders. | imported by role.py | — | — |
| `scripts/lib/role_paths.py` | lib | Which role directory a changed path sits in, and which deploy tag it maps to. | imported by land_tags.py, launch_gates.py, live_limit.py, precomputed.py | `test_role_paths.py` | — |
| `scripts/secrets_mgmt/rotation_tools.py` | secrets_mgmt | Every process boundary `secret_rotation.py` crosses, as one injectable object. | imported by _rotation_fakes.py, consumers.py, gen_doc_fragments.py, git_dates.py, host_secrets.py, pinned_rotation.py, secret_registry.py, secret_rotation.py, secrets.py, stale_copies.py | `test_rotation_tools.py` | — |
| `scripts/renderer/renderer_lib/roundtrip.py` | renderer | The round trip: build each placeholder directory and its stub twin with `flux build`, then compare. | imported by flux_probe.py, shadow_diff.py | `test_renderer_roundtrip.py` | — |
| `scripts/renderer/builders/route_copies.py` | renderer | What a route outside `k8s_namespace` names: its Middlewares, its TLSOptions and their CA. | imported by longhorn-ui's builder | — | — |
| `scripts/docs/catalog_lib/route_facts.py` | docs | Shared route facts for the reference generators. | imported by catalog_backup.py, catalog_facts.py, catalog_render.py, gen_role_glance.py, networking.py | `test_route_facts.py` | — |
| `scripts/docs/doc_values_lib/rows_hosts.py` | docs | The value rows whose docs are a host component's `CLAUDE.md`, a rule or a skill. | imported by doc_values.py | — | — |
| `scripts/docs/doc_values_lib/rows_roles.py` | docs | The value rows whose docs are a k8s role's `CLAUDE.md`. | imported by doc_values.py | — | — |
| `scripts/validate/validate_lib/rule_test_parts.py` | validate | Split a promtool rule-test file into parts that `promtool test rules` can run at once. | imported by alert_conventions.py, alert_rules.py | `test_rule_test_parts.py` | — |
| `scripts/renderer/template_filters/scrape_jobs.py` | renderer | Filters deriving plain Prometheus scrape jobs from `metrics` on containers_list. | imported by guard_jinja_env.py | — | — |
| `scripts/validate/validate_lib/scratch_clones.py` | validate | The scratch git clones `bootstrap_case.py` builds its packages from. | imported by bootstrap_case.py, bootstrap_plan.py | — | — |
| `scripts/lib/script_classify.py` | lib | How every first-party script under ``scripts/`` is run, derived from the tree. | imported by scripts.py | — | — |
| `scripts/lib/script_imports.py` | lib | Which scripts under ``scripts/`` import which, read from the source without running it. | imported by function_imports.py, script_classify.py | `test_script_imports.py` | — |
| `scripts/renderer/builders/secret.py` | renderer | `SecretRef`: a secret value a builder may interpolate and nothing else. | imported by isolation.py, payload.py | — | — |
| `scripts/renderer/builders/secret_bindings.py` | renderer | Where a builder module binds each name, for the secret-use check's rules. | imported by secret_state.py, secret_uses.py | — | — |
| `scripts/renderer/renderer_lib/secret_checks.py` | renderer | The renderer's secret checks: the five rules every placeholder render must pass (target slice R2). | imported by _template_scan.py, homelab_render.py | `test_renderer_secret_checks.py` | — |
| `scripts/secrets_mgmt/secrets_lib/secret_classify.py` | secrets_mgmt | Which rotation tier a secret's NAME puts it in. | imported by secret_registry.py | `test_secret_classify.py` | — |
| `scripts/renderer/builders/secret_imports.py` | renderer | Which library function a call reaches, for `secret_uses.refused_uses`. | imported by secret_state.py, secret_uses.py | — | — |
| `scripts/renderer/builders/secret_kinds.py` | renderer | What a value in a builder carries, for `secret_uses.refused_uses`, and where it is refused. | imported by secret_patterns.py, secret_state.py, secret_uses.py | — | — |
| `scripts/renderer/builders/secret_patterns.py` | renderer | What each part of a `match` pattern is matched against, for `secret_uses.refused_uses`. | imported by secret_uses.py | — | — |
| `scripts/secrets_mgmt/secrets_lib/secret_registry.py` | secrets_mgmt | Pure logic over the rotation registry: seeding, reconciliation, due dates and drift. | imported by gen_doc_fragments.py, pinned_rotation.py, secret_rotation.py, secrets.py | `test_secret_registry.py` | — |
| `scripts/renderer/builders/secret_state.py` | renderer | What a builder may change besides the values it builds, for `secret_uses.refused_uses`. | imported by secret_uses.py | — | — |
| `scripts/renderer/template_filters/secret_stubs.py` | renderer | The secret stub form of the shadow render (target slice R1). | imported by bundle_gates.py, context.py, homelab_render.py, shadow_diff.py | — | — |
| `scripts/renderer/builders/secret_tokens.py` | renderer | The tokens that stand in for secrets in a builder's two builds, and the check on the results. | imported by isolation.py | — | — |
| `scripts/renderer/builders/secret_unreadable.py` | renderer | The syntax `secret_uses.refused_uses` refuses whatever value it is handed. | imported by secret_state.py, secret_uses.py | — | — |
| `scripts/renderer/builders/secret_uses.py` | renderer | The static check on a builder's source: a secret sits only where it ships unchanged. | imported by secret_differential_child.py, source.py | — | — |
| `scripts/validate/validate_lib/secrets_case.py` | validate | The container case for a package that carries `secrets-unit` (H4.1c). | imported by case_groups.py, disarm_case.py, engine_case.py, host_package_cases.py, node_package_case.py | `test_secrets_case.py` | — |
| `scripts/backup/longhorn_reap_lib/selection.py` | backup | The two operator-selected Backup CR sets: a migrated volume's old chain, and retired seeds. | imported by backups.py | — | — |
| `scripts/deploy_tools/land_lib/serial_lock.py` | deploy_tools | Which landing of a serial PR holds the serial lock, read without taking it. | imported by host_tests.py, land_status.py, landing_blockers.py, line.py, pr_lock.py, resume.py, slots.py, turn.py | — | — |
| `scripts/renderer/builders/servarr.py` | renderer | The shapes the *arr apps share: their Deployment, exportarr sidecar and notification seed. | imported by bazarr's builder | — | — |
| `scripts/renderer/template_filters/service_tier.py` | renderer | Filters deriving per-tier sets from the `tier` field on containers_list entries. | imported by guard_jinja_env.py, longhorn_groups.py, service_tiers.py | — | — |
| `scripts/lib/service_tiers.py` | lib | The sets derived from each service entry's ``tier``, for readers outside Ansible. | imported by catalog_backup.py, fragments_storage.py, gen_doc_fragments.py, shed_set.py | — | — |
| `scripts/dev/fanout_lib/session_banner.py` | dev | The SessionStart banner a launched brief carries, read from the host it will run on. | imported by place.py | — | — |
| `scripts/validate/render_lib/setup_plane.py` | validate | The setup family of `render_templates.py`: every host component template, every name defined. | imported by render_templates.py | `test_render_setup_plane.py` | — |
| `scripts/renderer/renderer_lib/shadow.py` | renderer | Hash a render tree and count its stub tokens: the library behind `shadow_diff.py digest`. | imported by _render_audit.py, bundle_gates.py, shadow_diff.py | — | — |
| `scripts/dev/shard_prebuild.py` | dev | Which render prebuilds a pytest leg runs before its first test, and what they cost it. | imported by pytest_shard.py | — | — |
| `scripts/dev/shard_weight_gate.py` | dev | The measured shard-weight check: what CI's `pytest_shard.py --check-durations` step reports. | imported by pytest_shard.py | — | — |
| `scripts/diagnostics/probe_lib/shed_set.py` | diagnostics | `probe.py shed-set` — the k8s workloads to scale down when one node is lost. | imported by subcommands.py | `test_probe_shed_set.py` | — |
| `scripts/validate/render_lib/shell.py` | validate | The shell family of `render_templates.py`: every `*.sh.j2`, rendered, then linted. | imported by render_templates.py | `test_render_shell.py` | — |
| `scripts/validate/validate_lib/shell_lint.py` | validate | Render a Jinja-templated shell script, then lint the output with `bash -n` and shellcheck. | imported by shell.py | — | — |
| `scripts/validate/validate_lib/shipped_render.py` | validate | Render a template to the bytes the renderer ships, for the guards that lint the result. | imported by compose.py, setup_plane.py, shell.py, units.py | — | — |
| `scripts/dev/fanout_lib/signing.py` | dev | The signing-key gate: refuse a placement host whose commit signatures GitHub rejects. | imported by place.py, transport.py | `test_fanout_signing.py` | — |
| `scripts/deploy_tools/land_lib/sim/simulator.py` | deploy_tools | Replay a window's landings through `queue_machine.schedule` under a policy, to compare policies. | imported by figures.py, land_replay.py | — | — |
| `scripts/dev/fanout_lib/sizing.py` | dev | The model and effort a fan-out batch's implementer runs at, one rung of a fixed ladder. | imported by batch_run.py, launch.py, manifest.py, place.py, resume.py, review_record.py, review_unit.py | — | — |
| `scripts/deploy_tools/land_lib/slots.py` | deploy_tools | The landing slots: how many landings may poll GitHub between their merge and their verdict. | imported by _land_fakes.py, batch.py, batch_ahead.py, batch_members.py, land_status.py, merge.py, pipeline.py | `test_land_slots.py` | — |
| `scripts/renderer/renderer_lib/snapshot.py` | renderer | The `<tag>-snapshot` directory: one Job that snapshots a role's claims before `<tag>` applies. | imported by cronjob_gate.py, homelab_render.py, volume_revert.py | `test_renderer_snapshot.py` | — |
| `scripts/lib/snapshot_uv.py` | lib | The argv that runs a command from a snapshot checkout that shares its caller's venv. | imported by health_gate.py, host_wait.py | `test_snapshot_uv.py` | — |
| `scripts/backup/longhorn_reap_lib/snapshots.py` | backup | Reap Longhorn Snapshots left stranded by a tier move. | imported by longhorn_reap.py | — | — |
| `scripts/renderer/renderer_lib/soak.py` | renderer | The shared kind `soak`: one Job per revision that judges the services the revision changed. | imported by bundle.py, homelab_render.py | `test_renderer_soak.py` | — |
| `scripts/lib/socket_testing.py` | lib | Give a test a unix socket path the kernel accepts, and a listener that cannot leak. | no `__main__` guard; imported by test_fanout_clean_chain.py, test_socket_testing.py | `test_socket_testing.py` | — |
| `scripts/dev/findings_lib/solo_only.py` | dev | Which issues are solo-only: they cite the fan-out tooling, so no fan-out batch takes them. | imported by claim.py, launch_gates.py | — | — |
| `scripts/renderer/renderer_lib/sops_entries.py` | renderer | The `sops-manifest-entries` check (target slice R2). | imported by cluster_vars.py, homelab_render.py, secret_checks.py | — | — |
| `scripts/secrets_mgmt/sops_io.py` | secrets_mgmt | The SOPS write helper, which imports no other secrets_mgmt module. | imported by cluster_vars.py, rotation_tools.py | — | — |
| `scripts/renderer/builders/source.py` | renderer | A role builder's source files: parsed, and checked for secret uses as one module. | imported by isolation.py, role.py | — | — |
| `scripts/deploy_tools/land_lib/stale_base.py` | deploy_tools | A head whose base master has moved past: how far it moved, and the one branch update. | imported by batch.py, merge.py | `test_land_stale_base.py` | — |
| `scripts/secrets_mgmt/stale_copies.py` | secrets_mgmt | Which keys a rotation leaves stale after its own landing, read from ciphertext alone. | imported by land_tags.py | `test_stale_copies.py` | — |
| `scripts/deploy_tools/land_lib/stall.py` | deploy_tools | What the merge wait does about a head whose CI no longer moves on its own. | imported by merge.py | — | — |
| `scripts/deploy_tools/promote_lib/stateful.py` | deploy_tools | D5's stateful hold: the no-reset rule in `decide`, and the post `promote.py hold` sends. | imported by decision.py, promote.py | — | — |
| `scripts/dev/fanout_lib/status.py` | dev | Read every batch on one host in one call, and stop one. | imported by abandon.py, batch_board.py, clean.py, coordinators.py, fix_round.py, launch_gates.py, notify.py, place.py, review_ci.py, review_record.py, wait_probe.py | `test_fanout_status.py` | — |
| `scripts/dev/fanout_lib/status_view.py` | dev | The text view of `place status` and `place runs`: a count line, then what needs attention. | imported by place.py | `test_fanout_status_view.py` | — |
| `scripts/lib/stdlib_only.py` | lib | The modules a no-venv caller reaches, and the two checks that they import with the stdlib alone. | no `__main__` guard; imported by test_stdlib_only.py | `test_stdlib_only.py` | — |
| `scripts/dev/fanout_lib/stops.py` | dev | The fan-out batches that stopped for a person, and the line each agent stopped on. | imported by pipeline_timeline.py | `test_fanout_stops.py` | — |
| `scripts/deploy_tools/promote_lib/storage_rollout.py` | deploy_tools | `verify` during a Longhorn hop: when another name's failure is provisional, not final. | imported by verify_promotion.py | — | — |
| `scripts/diagnostics/probe_lib/stray_claims.py` | diagnostics | `probe.py stray-claims` — the live PersistentVolumeClaims that no role renders. | imported by subcommands.py | `test_probe_stray_claims.py` | — |
| `scripts/deploy_tools/land_lib/stuck_checks.py` | deploy_tools | A check run GitHub leaves pending under a completed check suite, which no wait outlasts. | imported by merge.py | — | — |
| `scripts/infra_map/style.py` | infra_map | The page's stylesheet, its status vocabulary, and the escape every view calls. | imported by diagram.py, html_views.py, render.py | — | — |
| `scripts/diagnostics/probe_lib/subcommands.py` | diagnostics | The list of probe.py's subcommands and the `REGISTRY` built from it: `--list` and dispatch. | imported by probe.py | — | — |
| `scripts/lib/summary.py` | lib | One line for many names that share a few reasons: a count for a big group, names for a small one. | imported by health_gate.py, wait.py | `test_summary.py` | — |
| `scripts/deploy_tools/promote_lib/supersede.py` | deploy_tools | `decide` promoting T over a verification in flight: when it may, and against what (D7.5). | imported by promote.py | `test_promote_supersede.py` | — |
| `scripts/deploy_tools/promote_lib/superseded.py` | deploy_tools | `verify` after a later run moved `prod` past T: the superseded verdict (slice D7.2). | imported by verify_promotion.py | — | — |
| `scripts/renderer/renderer_lib/suspension.py` | renderer | The rule against `suspend: false` on a Flux object (C3 *Suspension*, D5.1b). | imported by bundle.py, cluster.py | — | — |
| `scripts/dev/backprop_lib/sweep_signal.py` | dev | The sweep signal: a test failure that recurs on the nightly sweep. | imported by backprop.py | `test_backprop_sweep_signal.py` | — |
| `scripts/lib/syslog_socket.py` | lib | Send one syslog line from this process, so journald files it under the caller's unit. | imported by flux_host.py, tools.py | — | — |
| `scripts/lib/systemd_timer.py` | lib | A systemd timer's triggers read from its unit text, and a daily `OnCalendar=` expanded. | imported by host_reader.py, host_schedule.py, host_wait.py, lander.py, package_timers.py | — | — |
| `scripts/dev/affected_lib/table.py` | dev | The table of what each test module depends on, and which modules a diff can affect. | imported by affected_tests.py, host_tests.py, pytest_shard.py, record.py | `test_affected_table.py` | — |
| `scripts/lib/tag_kinds.py` | lib | The five per-tag Kustomization kinds a deploy tag may render beside `<tag>` (C3, D4.2, D5.1a1). | imported by _job_census.py, bundle.py, bundle_census.py, cluster.py, cronjob_gate.py, deletion_drill.py, flux.py, health_cronjob.py, ordering.py, prepull.py, render_diff_gates.py, role.py, roundtrip.py, snapshot.py, soak.py, standalone_map.py, stateful.py, tag_rule.py, verify_promotion.py, wait.py | — | — |
| `scripts/deploy_tools/tag_rule.py` | deploy_tools | The tag rule: a deploy tag leaves the bundle only with its role, and `flux` never leaves. | imported by promote.py, render_diff_gates.py | `test_tag_rule.py` | — |
| `scripts/diagnostics/probe_lib/takeover.py` | diagnostics | `probe.py takeover <tag>` — the fields Flux's first apply of a tag strips (D5.1g). | imported by subcommands.py, takeover_census.py | `test_probe_takeover.py` | — |
| `scripts/dev/fanout_lib/target.py` | dev | Which repo a batch works: its register, its primary checkout and the branch it merges to. | imported by _fanout_fakes.py, _review_fakes.py, abandon.py, autoland.py, batch_board.py, batch_holds.py, batch_run.py, boundaries.py, brief.py, claim_cli.py, claims.py, clean.py, findings.py, landing_blockers.py, launch.py, launch_gates.py, manifest.py, notify.py, own_surface.py, place.py, resume.py, review_ci.py, review_unit.py, stale_branches.py, status.py, transport.py | `test_fanout_target.py` | — |
| `scripts/renderer/renderer_lib/targets.py` | renderer | The k8s services the cluster renders, derived from `k8s/services.yml` and the role files. | imported by _render_audit.py, cluster.py, render_diff_gates.py | `test_renderer_targets.py` | — |
| `scripts/renderer/renderer_lib/task_inputs.py` | renderer | The render metadata and image builds a role's `defaults/main.yml` gives the renderer. | imported by bundle_census.py, cluster.py, images.py, restart.py | `test_renderer_task_inputs.py` | — |
| `scripts/dev/fanout_lib/telemetry.py` | dev | The OTEL resource attributes a fan-out batch's `claude -p` runs under. | imported by batch_run.py, launch.py | — | — |
| `scripts/lib/time_limit.py` | lib | A wall-clock limit on a block of code, for a call that sets no deadline of its own. | imported by build_docs.py, tested_tree.py | `test_time_limit.py` | — |
| `scripts/deploy_tools/land_lib/tools.py` | deploy_tools | Every process boundary a landing crosses, as one injectable object. | imported by _land_batch_fakes.py, _land_fakes.py, host_tests.py, host_wait.py, land.py, landing.py | `test_land_tools.py` | — |
| `scripts/renderer/template_filters/toposort.py` | renderer | Orders the k8s services. | imported by cluster.py, context.py, new_k8s_service.py, render_diff_gates.py | — | — |
| `scripts/dev/affected_lib/trace.py` | dev | Read which repository paths one traced process tree touched, from an `strace` log. | imported by pathspec.py, record.py | `test_affected_trace.py` | — |
| `scripts/dev/affected_lib/traced_pytest.py` | dev | Run pytest while logging which directory listings were the harness's own. | imported by record.py | — | — |
| `scripts/dev/findings_lib/tracked_paths.py` | dev | The tracked files an issue's cited paths resolve against. | imported by boundaries.py, transport.py | — | — |
| `scripts/renderer/builders/traefik_writers.py` | renderer | Which role builders write a Traefik object, read from their syntax without running them. | imported by toposort.py | — | — |
| `scripts/deploy_tools/land_lib/transitions.py` | deploy_tools | A landing's state, written at each change: a state record on the turn host and a syslog line. | imported by _land_status_fakes.py, batch_github.py, batch_members.py, ci.py, land_status.py, landing.py, merge.py, promotion.py, records.py | `test_land_transitions.py` | — |
| `scripts/dev/fanout_lib/transport.py` | dev | The transport seam: every process boundary the dispatcher crosses, as one injectable object. | imported by _fanout_fakes.py, abandon.py, autoland.py, batch_board.py, batch_holds.py, claims.py, clean.py, coordinators.py, gone_trees.py, headroom_probe.py, launch.py, launch_gates.py, notify.py, peer_trees.py, place.py, resume.py, review_unit.py, session_banner.py, status.py | — | — |
| `scripts/renderer/renderer_lib/tree_diff.py` | renderer | The difference between two rendered trees: dyff for YAML and JSON, a text diff for the rest. | imported by shadow_diff.py | — | — |
| `scripts/lib/tree_lock.py` | lib | The git-tree lock's path for Python readers (ADR-0011, ADR-0017). | no `__main__` guard; imported by test_tree_lock.py | `test_tree_lock.py` | — |
| `scripts/lib/tree_stack.py` | lib | Stack pull-request heads on a base, one merge each, as a landing batch lands them. | imported by tested_tree.py | `test_tree_stack.py` | — |
| `scripts/dev/backprop_lib/triage_signal.py` | dev | The triage signal: alerts whose falls the triage poller keeps finding no route for. | imported by backprop.py | `test_backprop_triage_signal.py` | — |
| `scripts/deploy_tools/land_lib/turn.py` | deploy_tools | The landing turn: one landing at a time from a PR's CI run to its merge. | imported by _land_batch_fakes.py, _land_fakes.py, _land_turn_fakes.py, _merge_wait_traces.py, batch.py, batch_ahead.py, batch_members.py, batch_stack.py, host_tests.py, land.py, land_status.py, pipeline.py, pr_lock.py, slots.py | `test_land_turn.py` | — |
| `scripts/dev/fanout_lib/unit_state.py` | dev | The read of a batch's systemd unit state, which rides a connection another read opened. | imported by resume.py, status.py, transport.py | — | — |
| `scripts/validate/render_lib/units.py` | validate | The units family of `render_templates.py`: every systemd unit, rendered and verified. | imported by render_templates.py | `test_render_units.py` | — |
| `scripts/diagnostics/probe_lib/uptime_robot.py` | diagnostics | `probe.py uptime-robot` — do the Uptime Robot monitors the docs name still exist and run? | imported by subcommands.py | `test_probe_uptime_robot.py` | — |
| `scripts/diagnostics/probe_lib/usage.py` | diagnostics | `probe.py usage` -- how the services are used, read from Prometheus and the IngressRoutes. | imported by critical_memory.py, subcommands.py | `test_probe_usage.py` | — |
| `scripts/renderer/renderer_lib/var_aliases.py` | renderer | Rule 5's vars-file clause. | imported by secret_checks.py | — | — |
| `scripts/dev/vendor_manifest.py` | dev | Vendor an upstream manifest into a role, pinned to the sha256 of the bytes it fetched. | imported by refresh_vendored_schemas.py | `test_vendor_manifest.py` | — |
| `scripts/deploy_tools/land_lib/verdict_log.py` | deploy_tools | Every landing's verdict, one JSON line per landing, in a file that outlives the session. | imported by host_tests.py, landing_verdicts.py, tools.py | `test_land_verdict_log.py` | — |
| `scripts/deploy_tools/land_lib/verdict_map.py` | deploy_tools | The verdicts a landing may end with in each state, and the check that holds a landing to them. | imported by handoff.py, land.py, pipeline.py | `test_land_verdict_map.py` | — |
| `scripts/dev/findings_lib/verify.py` | dev | Verify-by: the prose an issue stores about how to check it, and how `verify` reports it. | imported by register_cli.py | `test_findings_verify.py` | — |
| `scripts/deploy_tools/promote_lib/verify_handoff.py` | deploy_tools | The files `decide` hands `verify`: both bundles and the record of `prod`'s statuses. | imported by verify_promotion.py | `test_verify_handoff.py` | — |
| `scripts/deploy_tools/promote_lib/verify_promotion.py` | deploy_tools | `promote.py verify T` and the rest of contract C2's *Verification*. | imported by _land_wait_fakes.py, decision.py, promote.py, stateful.py, supersede.py | `test_verify_promotion.py` | — |
| `scripts/diagnostics/probe_lib/vip_placement.py` | diagnostics | `probe.py vip-placement` — does every ETP=Local VIP have a Ready endpoint on an announcing node? | imported by arr.py, subcommands.py | `test_probe_vip_placement.py` | — |
| `scripts/deploy_tools/promote_lib/wait.py` | deploy_tools | `promote.py land-wait`: wait until a promotion covers a merge commit. | imported by _land_fakes.py, _land_wait_fakes.py, land_flux.py, promote.py, promotion.py, wait_reads.py | — | — |
| `scripts/dev/fanout_lib/wait_probe.py` | dev | The `fanout` source for cc-wait: a fan-out run's batches, read through `fanout.py place status`. | no `__main__` guard; imported by test_fanout_probe.py, test_fanout_ssh_reuse.py, test_fanout_status_lander.py | — | — |
| `scripts/lib/wait_reading.py` | lib | The answer a cc-wait source gives: a state and a detail, typed until the print. | imported by flux.py, headroom_probe.py, land_probe.py, landing_clear.py, new_issue_probe.py, wait_probe.py | `test_wait_reading.py` | — |
| `scripts/deploy_tools/promote_lib/wait_reads.py` | deploy_tools | The live reads `promote.py land-wait` makes, against the forge, the host and the checkout. | imported by land_flux.py, promote.py | — | — |
| `scripts/renderer/builders/wireguard.py` | renderer | The WireGuard sidecar that tunnels a pod's egress through Mullvad. | imported by qbittorrent's builder | — | — |
| `scripts/dev/findings_lib/withhold_cli.py` | dev | The subcommands that withhold an issue from `next` and `claim`: `defer`, `block` and `manual`. | imported by command_table.py, report_cli.py | — | — |
| `scripts/renderer/builders/workload.py` | renderer | The pod and container shapes every long-running workload shares. | imported by crowdsec.py, digest_job.py, servarr.py, wireguard.py | — | — |
| `scripts/lib/worktree_label.py` | lib | The `.claim` label a session writes into a worktree whose name Claude Code generated. | imported by label_worktree.py | `test_worktree_label.py` | — |
| `scripts/lib/worktree_owner.py` | lib | Which Unix user's clone a worktree branch belongs to, read from the branch name alone. | imported by claim.py, target.py | — | — |
| `scripts/lib/worktree_testing.py` | lib | Limit a removal test's in-use check to the processes the test itself starts. | no `__main__` guard; imported by test_fanout_clean.py, test_fanout_clean_real_git.py | — | — |
| `scripts/lib/worktrees.py` | lib | This repo's view of a Claude session worktree, over the dotfiles `claude_worktree` library. | imported by _findings_fakes.py, boundaries.py, claim.py, clean.py, coordinators.py, findings.py, held_branches.py, peer_trees.py, stale_branches.py, target.py, transport.py | `test_worktrees.py` | — |
| `scripts/lib/yaml_fast.py` | lib | `yaml.safe_load` backed by libyaml, which parses the same schema an order faster. | imported by _job_census.py, _land_wait_fakes.py, _renovate.py, _sops_type_proof.py, alert_conventions.py, asset_pins.py, atoms.py, bootstrap_drill.py, bundle_census.py, bundle_gates.py, catalog_backup.py, ci_contexts.py, cluster.py, cluster_dry_run.py, cluster_pin.py, cluster_pins.py, cluster_vars.py, cluster_vars_check.py, compose.py, consumers.py, context.py, deletion_drill.py, documents.py, flux_components.py, flux_probe.py, flux_substitution.py, forward_only.py, fragment_readers.py, fragments_hosts.py, fresh_cluster_drill.py, gen_doc_fragments.py, gen_host_rules.py, git_dates.py, ha_state_checks.py, ha_state_model.py, health_plumbing.py, health_vendored.py, host_compose.py, host_packages.py, host_secrets.py, host_shared.py, host_spec.py, host_specs.py, hosts.py, images.py, invocation_sites.py, jinja_filters.py, k3s_binary_sum.py, k8s_autodeploy_counts.py, k8s_roles.py, k8s_yaml.py, land_tags.py, lander.py, landing_blockers.py, longhorn_upgrade.py, monitor_checks.py, object_loss.py, package_roots.py, package_timers.py, placeholders.py, readers.py, reboot_window.py, recovery_kit.py, refresh_vendored_schemas.py, render_diff_gates.py, render_guard.py, retirements.py, role_installs.py, rotation_tools.py, roundtrip.py, rows_roles.py, rule_test_parts.py, servarr.py, setup_plane.py, shadow.py, shadow_diff.py, snapshot.py, soak.py, sops_entries.py, state.py, stateful.py, stdlib_only.py, suspension.py, takeover.py, task_inputs.py, validate_ha_config.py, var_aliases.py, vendor_manifest.py, verify_promotion.py | `test_yaml_fast.py` | — |

## Run by hand

37 script(s) — a person runs it.

| Script | Directory | What it does | Reached by | Tests | Exit codes |
|---|---|---|---|---|---|
| `scripts/dev/fanout_lib/autoland.py` | dev | Land the PRs of finished daniel-server fan-out batches that are safe to land unattended. | no automated caller in the tree | `test_fanout_autoland.py` | — |
| `scripts/validate/cluster_dry_run.py` | validate | Dry-run the branch's k8s render against the live API server, with no secret decrypted. | no automated caller in the tree | — | — |
| `scripts/dev/duplicate_tests.py` | dev | List the test functions whose bodies are identical, grouped. | no automated caller in the tree | `test_duplicate_tests.py` | — |
| `scripts/backup/etcd_restore_drill.sh` | backup | prove an off-box etcd snapshot actually restores, without an outage. | host_inputs.py (a person runs it) | — | — |
| `scripts/grafana/export_grafana_dashboards.py` | grafana | Export the *customized* Grafana dashboards from the live DB into code. | no automated caller in the tree | `test_export_grafana_dashboards.py` | — |
| `scripts/dev/fanout.py` | dev | The issue-fanout tooling: place batches, wait on them, run a review unit, sum the reviews. | clean.py (a person runs it) | — | — |
| `scripts/grafana/fetch_grafana_dashboards.py` | grafana | Fetch + adapt Grafana community dashboards for headless (provisioned) use. | no automated caller in the tree | `test_fetch_grafana_dashboards.py` | — |
| `scripts/diagnostics/flux_wait.py` | diagnostics | The `flux` source for cc-wait: one Flux Kustomization, Ready at an expected commit. | no automated caller in the tree | — | — |
| `scripts/deploy_tools/land_lib/host_tests.py` | deploy_tools | A draft's affected tests, run on daniel-box while its landing waits for the turn. | no automated caller in the tree | `test_land_host_tests.py` | — |
| `scripts/dev/label_worktree.py` | dev | Label this worktree with what it works on, for a worktree whose name Claude Code chose. | no automated caller in the tree | `test_label_worktree.py` | — |
| `scripts/deploy_tools/land_lib/land_probe.py` | deploy_tools | The `land` source for cc-wait: one detached landing's state, read from its log. | no automated caller in the tree | `test_land_probe.py` | — |
| `scripts/deploy_tools/land_replay.py` | deploy_tools | Replay a window of recorded landings through the landing queue's `schedule`, under each policy. | no automated caller in the tree | `test_land_replay.py` | — |
| `scripts/diagnostics/landing_clear.py` | diagnostics | The `landing-clear` source for cc-wait: whether anything in CLAUDE.md's *When to wait* blocks. | no automated caller in the tree | `test_landing_clear.py` | — |
| `scripts/backup/longhorn_reap.py` | backup | Delete Longhorn Backup and Snapshot objects that no RecurringJob will ever prune. | backups.py (a person runs it) | — | — |
| `scripts/dev/new_k8s_service.py` | dev | Scaffold a k3s service role from its name, image and port, instead of copying a sibling. | no automated caller in the tree | `test_new_k8s_service.py` | — |
| `scripts/dev/pipeline_timeline.py` | dev | Join each merged PR's stage timestamps into one row, and keep a dated snapshot of them. | no automated caller in the tree | `test_pipeline_timeline.py` | — |
| `scripts/diagnostics/postflight.py` | diagnostics | Verify the post-deploy setup that Ansible can't do (docs/recovery/host-bring-up.md §9). | no automated caller in the tree | `test_postflight.py` | — |
| `scripts/dev/pr_changed_files.sh` | dev | List the files a pull request changes, and say whether its scoped CI run can be trusted. | no automated caller in the tree | — | — |
| `scripts/backup/prune_backups.py` | backup | Drain stranded Longhorn volume prefixes straight out of B2, with credentials from SOPS. | no automated caller in the tree | — | — |
| `scripts/backup/purge_hidden_versions.py` | backup | Delete the hidden versions of pruned Longhorn objects in the B2 weekly bucket now. | no automated caller in the tree | `test_purge_hidden_versions.py` | — |
| `scripts/validate/refresh_vendored_schemas.py` | validate | Re-download the vendored JSON schemas this repo checks rendered config against. | no automated caller in the tree | `test_refresh_vendored_schemas.py` | — |
| `scripts/dev/renovate_rebase.py` | dev | Tick the rebase checkbox in a Renovate PR's body so Renovate refreshes the branch. | no automated caller in the tree | `test_renovate_rebase.py` | [0, 1, 2, 3, 64](#scriptsdevrenovaterebasepy) |
| `scripts/dev/repo_guards.py` | dev | Run the repo-wide guards that no test beside a change reaches, once before opening a PR. | brief.py (a person runs it) | `test_repo_guards.py` | — |
| `scripts/dev/run_as_cron.sh` | dev | run a command in the environment cron actually gives it. | no automated caller in the tree | `test_run_as_cron.py` | — |
| `scripts/deploy_tools/runbook_gates.py` | deploy_tools | Run one runbook's stop conditions in order, exit code naming the first failure. | etcd_restore.py (a person runs it) | — | [0, 64, 69](#scriptsdeploytoolsrunbookgatespy) |
| `scripts/freshrss/scrape_feed.py` | freshrss | Find a feed source for a site without RSS, and check FreshRSS XPath scraping rules. | no automated caller in the tree | `test_scrape_feed.py` | — |
| `scripts/renderer/tests/secret_differential/secret_differential.py` | renderer | Compare the secret-use check at two revisions over every case matrix. | no automated caller in the tree | `test_secret_differential.py` | — |
| `scripts/renderer/tests/secret_differential/secret_differential_child.py` | renderer | Run `refused_uses` over the cases on stdin, in a process that imports one renderer tree. | no automated caller in the tree | — | — |
| `scripts/backup/seed_volume_backup.py` | backup | Give one Longhorn volume its first backup now, instead of waiting for its recurring job. | no automated caller in the tree | — | — |
| `scripts/z2m/set_device_option.sh` | z2m | set one Zigbee2MQTT device option over MQTT and confirm it applied. | no automated caller in the tree | `test_set_device_option.py` | — |
| `scripts/dev/stale_branches.py` | dev | Report the branches on origin that no open PR and no claim holds, idle for a week or more. | no automated caller in the tree | `test_stale_branches.py` | — |
| `scripts/renderer/standalone_map.py` | renderer | Write the standalone-value guard's key map from a placeholder render (target slice R2). | no automated caller in the tree | — | — |
| `scripts/diagnostics/storage_smoke.py` | diagnostics | Prove Longhorn can bind a volume on a new cluster, by binding one and removing it. | no automated caller in the tree | `test_storage_smoke.py` | — |
| `scripts/dev/takeover_census.py` | dev | List the managed fields a Flux takeover strips or leaves behind, from two JSON inputs (H1.1j). | no automated caller in the tree | `test_takeover_census.py` | — |
| `scripts/diagnostics/ui_login.py` | diagnostics | Mint a Playwright storage-state file holding a logged-in Authelia session. | ui_mcp.sh (a person runs it) | `test_ui_login.py` | — |
| `scripts/diagnostics/ui_mcp.sh` | diagnostics | Launch @playwright/mcp against this homelab's LAN routes. | no automated caller in the tree | — | — |
| `scripts/backup/volume_revert.py` | backup | Revert one service's Longhorn volumes to the snapshot its `<tag>-snapshot` Job took. | stateful.py (a person runs it) | — | — |

## Exit codes

17 entry point(s) declare a contract in `scripts/lib/exit_codes.py`, which is where these tables are rendered from. Every other script here exits 0 or non-zero and says nothing more; 64 is a usage error and 75 a temporary failure wherever they appear, because each family names the same spine.


### `scripts/deploy_tools/land.sh`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `LAND_SETTLED` | deployed and settled, or there was nothing to deploy. | — |
| 1 | `LAND_FAILED` | CI red or unproven, a change needing a hand, a tag no k8s entry declares, a held or failed promotion, a failed health gate, or a PR closed, conflicting or with red CI. | — |
| 64 | `LAND_BAD_ARGS` | the command line is wrong. | — |
| 75 | `LAND_GAVE_UP` | gave up waiting — a budget elapsed, no promotion covered the merge in time, the health gate could not read its store, or no host package containing the merge is published, or another landing of the PR is live, so no landing started. | — |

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
| 4 | `UNLANDED_PR_RED` | `unlanded`: a red or conflicting PR. | — |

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
| 1 | `FANOUT_PLACE_FAILED` | `launch`: refused before placing (a claim holder, a live batch, an issue fetch or label, a solo-only or shared-file issue), or a batch failed to launch. `status`: a batch is parked, needs-input, no-pr, no-verdict, no-report or throttled. | stderr names the refusal; for `status`, read the batch's line. |
| 3 | `FANOUT_PLACE_NOTHING_PLACED` | `launch` placed nothing: no host had headroom, the ssh budget or the live-batch cap refused, or every issue's claim was refused. | — |
| 4 | `FANOUT_PLACE_NO_HOST_READABLE` | no host's headroom could be read. | — |
| 5 | `FANOUT_PLACE_BATCH_FAILED` | `status`: a batch failed: its unit exited non-zero or its session set is_error. | Read the stderr tail on the batch's line. |
| 6 | `FANOUT_PLACE_NO_SIGNING_HOST` | no candidate host signs commits GitHub verifies, or the registered signing keys could not be read. | — |
| 7 | `FANOUT_PLACE_PARTLY_LAUNCHED` | `launch` started batches, but at least one issue's claim was refused and dropped. | Each `dropped` line on stderr names an issue no batch carries. |
| 8 | `FANOUT_PLACE_LOCK_TIMEOUT` | `launch` did nothing: another launch held the launch lock for the whole wait. | stderr names the holder's pid and run; run `launch` again once it has ended. |
| 64 | `FANOUT_PLACE_BAD_ARGS` | the command line is wrong: a malformed --batch, an unregistered --repo, or a run-id with no manifest. | — |
| 75 | `FANOUT_PLACE_UNREAD` | `status`: a host's read timed out and no batch reported anything worse. | Run `status` again; the batches on that host may still be running. |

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

### `scripts/backup/b2_drain.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `B2_DRAIN_OK` | every requested volume drained, or would be. | — |
| 1 | `B2_DRAIN_REFUSED` | at least one requested volume was refused, for example because it is still live. | — |
| 2 | `B2_DRAIN_ERRORED` | the drain or a B2 API call failed mid-run, including a failed post-delete verification. | — |
| 64 | `B2_DRAIN_BAD_ARGS` | the command line is wrong: a missing credential, an unreadable input file, or no volumes named. | — |

### `scripts/infra_map/gen_infra_map.py`

| Exit | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `INFRA_MAP_OK` | the map was written, or was already current. | — |
| 2 | `INFRA_MAP_LIVE_UNREADABLE` | live collection lacked a required tool, so the previous map was left in place. | — |
| 64 | `INFRA_MAP_BAD_ARGS` | the command line is wrong. | — |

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

23 script(s) document how to invoke themselves. The rest take `--help`, which every catalogued entry point answers with exit 0 (`scripts/lib/tests/script_census/test_entry_points_answer_help.py`).


### `scripts/docs/reference/backlog.py`

```
uv run python scripts/docs/reference/backlog.py --out docs/reference/backlog.md
```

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

### `scripts/infra_map/gen_infra_map.py`

```
uv run python scripts/infra_map/gen_infra_map.py                     # default output path
uv run python scripts/infra_map/gen_infra_map.py -o /tmp/map.html
uv run python scripts/infra_map/gen_infra_map.py --no-live           # declared state only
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
land.sh --pr 574 --tags sonarr,radarr    # skip derivation, scope by hand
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

### `scripts/dev/fanout_lib/notify.py`

```
notify.py --batch 4602 --unit fanout-4602 --branch worktree-fanout-4602         --repo DanielH2018/server
```

### `scripts/dev/fanout_lib/place.py`

```
fanout.py place read
fanout.py place launch --batch 1345,1386 [--batch 1288] [--host daniel-box] [--no-review]
fanout.py place launch --repo DanielH2018/dotfiles --batch 763
fanout.py place claim --batch 1345,1386 [--batch 1288]
fanout.py place status <run-id>
fanout.py place stop <run-id> [batch]
fanout.py place resume <run-id> <batch> [--log PATH]
fanout.py place clean <run-id>
```

### `scripts/dev/fanout_lib/review_stats.py`

```
fanout.py stats [--dir DIR ...] [--since YYYY-MM-DD] [--json]
```

### `scripts/dev/fanout_lib/review_unit.py`

```
fanout.py review --batch 1345-1386 --repo DanielH2018/server < .fanout/brief.md
fanout.py review --batch 1345-1386 --repo DanielH2018/server --resume-conflict < .fanout/brief.md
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
