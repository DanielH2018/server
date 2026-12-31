# `hosts/components/docs-refresh`

## Autonomous-role contract (the refresh publishes generated docs with no human in the loop)

Twice daily (06:17 and 18:17, daniel-box only), docs-refresh regenerates the reference pages and
rebuilds the site. Once a week it also saves the pages to the repo, through a PR that a detached
landing merges (`hosts/components/docs-refresh/templates/docs-refresh.sh.j2:save_due`).

- **Scope:** two derived paths and nothing else — `docs/reference/` and
  `docs/assets/generated/`; a write outside them degrades the run. Every step runs in the
  cron's own worktree, `/var/lib/homelab/docs-refresh.d/tree`, so the primary checkout is
  never written.
- **Mode:** degrade, never abort. A failing generator sets `GENERATORS_OK=0`, publishes what
  succeeded and reports DOWN. A commit hook that fails stops the run, which then publishes
  nothing and reports DOWN. The unit fails only when no verdict could be written. The timer's
  enable link arms it, and dropping the link from a package version, or reverting this
  component, stops the timer on the install that drops it.
- **Tests:** the run starts none. CI tests the PR, and a save that never lands is reported by
  age: a run that publishes reads DOWN when the last save on master is more than nine days old
  (`hosts/tests/repo_crons/test_docs_refresh_heartbeat.py::test_a_save_that_has_not_landed_in_nine_days_reports_down`).
- **Abort valves:** one, at the publish. Every byte is regenerated, so each publish first
  deletes the earlier save branches on origin, which closes their PRs
  (`scripts/deploy_tools/publish_pr.py:drop_older`). When that fails, nothing is published.
- **Authoritative sources:** the primary checkout's HEAD, which the tree is checked out at and
  cleaned of every untracked and ignored file. The cluster Prometheus is the source of
  `docs/assets/generated/critical-memory-p95.json`, the 7-day p95 of each container at a tier's PriorityClass
  (`scripts/docs/reference/critical_memory.py:hold_drifted`). When a fresh p95 grows past
  twice a container's live memory request, that container keeps its previous figure, so the
  suite's `tier-memory-request-covers-half-its-p95` row stays green. The generator
  fails, the run publishes the rest and reads DOWN, and the alert names the container until a
  PR raises its request.
- **Required evidence:** `status=<up|down> <msg>` in the log, and `docs-refresh.prom` in the
  node_exporter textfile directory, which `CheckFailed` and `CheckNotReporting` read.
- **Next-run review:** before adding a third staged path, check no prek hook matching it can fail
  on generator output. Such a hook stops every run. Vale is the one kept exception: it lints
  `docs/assets/generated/fragments/`, and a Vale error there reports DOWN until someone fixes the
  generator.
- **`PUSH_STATUS` defaults to `down`,** so a code path that forgets to set it reports a failure.
- **The tree persists between runs,** because the detached landing runs `land.py` from it.
  `prepare_tree` runs `git clean -ffdx` in it and keeps only `.venv`.
- **Each failing run keeps its own log** in `/var/lib/homelab/docs-refresh.d`, named
  `failure-<UTC start>.log`. The script keeps the newest five.
- **A command's output goes into the `status=` message as one line.** The journal splits a record at
  each newline.

ENFORCED: hosts/lib/tests/components/test_docs_refresh_component.py, and
hosts/tests/repo_crons/test_docs_refresh_heartbeat.py, which runs the rendered script whole.
