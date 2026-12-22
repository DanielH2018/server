# `hosts/components/eval-sweep`

## Autonomous-role contract (the sweep publishes eval results with no human in the loop)

Weekly (Sunday 02:00, daniel-box only), the sweep grades the cases under `evals/cases/`, rolls
the result into `evals/history.json`, then publishes it.

- **Scope:** run the existing cases and commit the trended result; never edits a case, an agent or a
  skill definition, and never runs the eval engine's live-smoke path. It skips each case
  `evals/trend.py --skip-list` names: STABLE in its last three runs of the current epoch, and
  recorded in the last run. It runs every case when the epoch differs from the last recorded
  run's, when no full run is recorded in the last 27 days, or when the skip list fails. Every
  step after the key gate runs in the cron's own worktree, `/var/lib/homelab/eval-run.d/tree`,
  so the primary checkout is never written.
- **Session reach:** a graded session runs as `sys_user` in permission mode `default`, with no
  tool, no MCP server, no hook, no memory and no `CLAUDE.md`. The judge that grades its answer has
  `StructuredOutput` alone, which returns the verdict. So no session can read or write a file, run
  a command or open a connection. The `claude` program itself calls the Anthropic API and writes a
  transcript under `~/.claude/projects/`. The text a session reads is the case, the agent or skill
  file, the rubric and the graded answer: tracked files of this repo and the dotfiles repo, and
  nothing fetched. `evals/tool_check.py` starts both kinds of session with the engine's own flags
  and no key before the first paid call. Any other tool or any MCP server ends the run down
  (ENFORCED: `evals/tests/test_tool_check.py`). The script around the sessions keeps `sys_user`'s
  reach, because it commits, signs and opens the PR.
- **Operator ruling, 2026-12-22:** this sweep is the one exception to the rule that no session a
  timer starts runs as `sys_user`. It holds while the sessions have no tools. Giving a case a
  tool, or running the engine's live cases from a timer, needs its own user and unit first.
- **Spending:** the key is `anthropic_api_key`, and only the engine call is handed it. A graded
  call stops at $0.75 and a judge call at $0.50, each tried up to three times. The sweep stops
  before the next agent once its calls reach `SWEEP_BUDGET_USD`, $25, so it can pass that by one
  agent's cost. A stopped sweep reports down and records nothing (ENFORCED:
  `hosts/tests/repo_crons/test_eval_run_failure_path.py`).
- **Mode:** binary, no dial — hermetic when the API key exists, else a no-op reporting UP. The
  timer's enable link arms the unit, and dropping the link from a package version, or reverting
  this component, stops the timer on the install that drops it.
- **Authoritative sources:** the chezmoi eval engine's own grading, never a cached report, run
  over the primary checkout's HEAD, which the tree is checked out at and cleaned of every
  untracked and ignored file.
- **Abort valves:** the unlanded-branch guard; the empty-key gate; the tool check; the sweep
  budget; an engine exit 2, which refused an argument such as the skip list, ends the run down
  and records nothing.
- **Required evidence:** `status=<up|down> <msg>` in the log, and `eval-run.prom` in the
  node_exporter textfile directory, which EvalSweepFailed and EvalSweepNotReporting read.
- **Next-run review:** before widening scope, read the last few `evals-history/*` PRs this unit
  opened for what regressed or flaked. `docs/hosts/host-baseline-record.md`'s *The eval sweep, in
  detail* has the REGRESSED-case commit rule and why there is no non-hermetic fallback.

ENFORCED: hosts/lib/tests/components/test_eval_sweep_component.py, and the tests in
hosts/tests/repo_crons/test_eval_sweep_cron.py and test_eval_run_failure_path.py, which read the
rendered script.
