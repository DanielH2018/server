# The recurring failure classes

This page turns the failure patterns the review corpus keeps rediscovering into one
record: a class, the incidents that named it, an executable detector where one exists, and
what still needs a human. Classes 1 to 8 come from a 2026-08-27 survey of the whole
memory store — every entry in `docs/reference/backlog.md`'s sibling ledgers is an instance of
one of them. Classes 9 and 10 come from a 2026-12-02 read of 60 days of master history and
the issue register. Read a class before filing a new finding as novel; if it belongs to one, the
class's remedy is the thing to reach for, not another memory entry.

**Deleting a detector is a remedy here, not a regression.** A detector retires when its subject
is gone or when a census or schema check already covers it. `.claude/rules/python-layout.md`
(*A check retires when its subject does*) owns the conditions and the citation rule.
`.claude/skills/homelab-review/SKILL.md` step 7 carries the trigger that fires during a review.
Retiring the last detector a row cites is a different move: that row's coverage drops, so edit
the table to say so rather than leaving the cell empty.
`tests/repo/docs/test_failure_class_detectors.py` fails a row that lost its citation.

Each detector cell below cites a test node id, in the form `path/to/test_file.py` plus
`::test_name`. `tests/repo/docs/test_failure_class_detectors.py` parses this table and
asserts every cited node id resolves to a real test in the tree — the same citation shape
`tests/repo/docs/test_documented_paths_exist.py` already checks for docs generally, applied
here to one page's own claims about coverage. The two guards check different things: that one
proves a node-id citation ANYWHERE in the docs resolves; this page's own meta-test additionally
proves every ROW carries a citation and that the table has not shrunk below its
floor, so a row that quietly lost its detector cannot pass by going empty.

## Coverage table

| # | Class | Incidents cited | Detector | Coverage | What only a human catches |
|---|-------|------------------|----------|----------|----------------------------|
| 1 | Findings get an adversarial pass; fixes get none | 6 of 14 fixes refuted (2026-08-25), 5 of 13 unsafe (2026-08-24) | `tests/repo/census_rows/test_census_rows_text.py::test_census_row_holds_on_the_tree` (row `fix-skeptic-pass-is-still-instructed`, in `tests/repo/_config_rows.py`) | PARTIAL | The guard only proves the fix-skeptic instruction still exists in the skill. Whether a given review session actually dispatched a `skeptic` per remediation, and whether that verdict was honest, is judged by the person reading the report — no test can watch a session run. |
| 2 | The check observes a proxy, not the property | `authelia-302-does-not-prove-the-backend`, `readonly-sa-rollout-restart-reads-as-success`, `image-smoke-false-fails-cli-entrypoint-images`, and six more | `scripts/validate/tests/repo_checks/test_every_validator_has_a_red_proof.py::test_every_validator_has_a_proof_it_can_go_red` | PARTIAL | Scoped to the five modules in `scripts/validate/`. A repo-wide version was measured before writing this page: a fixed rejecting-half vocabulary (`_is_flagged`, `_is_denied`, `_rejects`) missed genuine negative tests written with different words — `.claude/hooks/tests/bash_guards/test_claude_guard_import.py::test_bootstrap_raises_when_the_deploy_is_missing` has a real rejecting case (it asserts the bootstrap raises rather than serving a stale fallback) a name scan cannot recognize. Deciding whether a new check needs a red-proof pair, and confirming its pair uses whatever vocabulary that file already speaks, stays a human read per file. |
| 3 | Empty is read as clean | `kuma-exports-only-monitors-that-have-beaten`, `cron-path-omits-usr-local-bin`, `longhorn-volume-cr-has-no-status-volumename`, `readonly-sa-forbidden-on-secrets` | `scripts/diagnostics/tests/probe_alerts/test_probe_monitors.py::test_no_watchdog_is_unreadable_rather_than_clean`; `scripts/dev/tests/repo_tools/test_run_as_cron.py::test_expect_output_fails_a_silent_success`; `tests/repo/census_rows/test_census_rows_roles.py::test_census_row_flags_its_red_subjects_and_passes_its_green_ones` (row `only-a-backup-query-reads-status-volumename`) | PARTIAL | Each cited detector covers the one incident it was built for. Recognizing that a NEW query's empty result means "broken" rather than "nothing to report" needs the author to know what a non-empty result would have looked like — that judgment does not generalize into a pattern a script can check. |
| 4 | A guard's selector drifts from the hazard's extent | Nine guards broke on a vacuous glob-based census across six PRs (#838, #846, #852, two in #858, four in the monitor-bridge package move) | `tests/repo/census_rows/test_census_rows_suite.py::test_census_row_holds_on_the_tree` (row `glob-census-carries-a-non-vacuity-assertion`) | PARTIAL | The detector proves a glob-based census is not silently empty; it cannot prove the census covers the right SET. A derivation that narrows the list it replaces — the incident that named this class — still needs a human to measure the new selector against the one it replaces. Scoped to `tests/repo/`, `scripts/tests/`, and `scripts/*/tests/`, measured clean before shipping; the other `tests/` subdirectories were not swept, because a crude version of this same regex over them cannot tell a real gap from a `tmp_path` fixture without a human reading each file — exactly the class-4 trap this page documents. |
| 5 | Sequences treated as transactions | `kubectl-apply-leaves-orphaned-objects`, `kubectl-apply-leaves-stale-secret-keys`, `dual-tagged-task-skipped-by-either-skip-tag`, `longhorn-retain-is-per-job-not-per-volume` | `tests/deploy/test_manifests_prune.py::test_every_caller_arms_the_prune_but_the_decided_exclusions` | PARTIAL | Flux's `prune: true` removes an object the bundle stops declaring, and D2's publish census guards the bundle. `kubectl apply` leaving a removed Secret key live has no detector at all — CLAUDE.md's own remedy is "patch them out and verify" by hand. Whether a new multi-step sequence needs ordering or atomicity enforcement is a design call made once per sequence; `kubectl apply --prune` is the tempting general fix and is unsafe as usually written, so this class stays mostly human-judged. |
| 6 | Restart is not recreate | Pi containers losing network across a reboot; the docker-proxy stale socket inode; the VPN sidecar's kill-switch rules; Longhorn's `markRemoved` snapshot CR | `tests/services/scraping/test_extra_probe_targets.py::test_pi_port_dead_fires_on_a_refused_connect_and_names_the_recreate_hint` | PARTIAL | Only the Pi-reboot instance has a detector, and it catches one shape (a published port that stopped listening). `PiPortDead` fires on the refused connect, and its `promtool` firing case in `k8s/roles/observability/tests/rules/extra-probes.test.yaml` runs the rule against a closed `wg-easy` port. The up-with-no-ports attribution went with glances (#2004), so the description carries the recreate hint and `docker ps` on the Pi settles which it is. The other three named instances have no detection: recognizing that a NEW restart re-enters the same broken state, rather than clearing it, needs a human who knows what state the restart does not touch. |
| 7 | The execution context is not the shell you developed in | `ansible-target-selects-vars-not-the-machine`, `ssh-lands-in-home-not-repo`, the doc guards that walked into sibling worktrees, and CI gates that read the calendar or a release CDN (all three master reds from 2026-10-16 to 2026-10-25) | `scripts/dev/tests/repo_tools/test_run_as_cron.py::test_expect_output_fails_a_silent_success`; `tests/repo/ratchets/test_tracked_python_hazards.py::test_no_tracked_file_rglobs_from_repo_root`; `tests/repo/ratchets/test_tracked_python_hazards.py::test_no_test_file_reads_the_live_clock`; `tests/repo/census_rows/test_census_rows_workflows.py::test_census_row_holds_on_the_tree` (row `workflow-downloads-retry-every-error`) | FULL | Every recorded incident shape has a standing regression guard: a cron's stripped environment (`run_as_cron.sh --expect-output`), a root-anchored `rglob` walking into `.claude/worktrees/`, a test reading the live clock (an imported bare `today()` included), and a release download that does not retry a 403. A shell-context mismatch this repo has not hit yet — a new tool, a new host — still needs a person to notice the output looked too clean. |
| 8 | Prose asserts facts nothing re-derives | `readonly-sa-forbidden-on-secrets` (docs said "get list watch"), `deploy-time-is-83-percent-waiting`, `autodeploy-counts-must-be-measured-not-computed` | `tests/repo/docs/test_documented_paths_exist.py::test_every_line_numbered_path_cited_in_the_docs_exists` | FULL | Covers every `file:line` citation across the operator docs. A prose CLAIM with no citable anchor — a stated count, a described behavior with no file reference — is not something this guard can check; the CLAUDE.md rule on "docs quote current values" and its own guard cover the counts, and a factual claim with no citation at all still needs a reader who knows the system to catch it. |
| 9 | A transient refusal is read as a final answer | About 29 fixes from 2026-10-03 to 2026-12-02: a GitHub rate-limit 403 read as a pending CI verdict and fixed one caller at a time, a 503 during a k3s upgrade failing the soak (#7586), a CDN 403 that `curl --retry` does not retry, one failed fetch reported as a refused landing | `scripts/deploy_tools/tests/release/test_await_ci_rate_limit.py::test_a_rate_limit_403_is_not_read_as_a_pending_verdict`; `scripts/dev/tests/fanout_review/test_fanout_review_processes.py::test_a_rate_limited_head_read_is_waited_out_rather_than_read_as_no_head` | PARTIAL | `scripts/lib/gh_rate_limit.py` owns the GitHub rate-limit wait, and a caller that runs `gh` and reads its exit code passes the call to `gh_rate_limit.retried`. A 2026-12-03 read of every call site the issue's grep finds, in 40 files, found one unattended caller that misread a refusal: the fan-out review pipeline. The rest make a single attempt on purpose: a probe or a polling loop whose next pass is the retry, a fail-closed gate, or an operator's CLI. No non-GitHub caller needed a retry, so other HTTP has no shared helper. No census row can tell the hazard from sound code: the hazard is what a caller does with a failure, not the call, and a text census misses calls made through `lib.gh.gh`, `github_rest.github_get` or an injected runner. Whether a NEW single attempt should retry stays a call per site. |
| 10 | A function's input space is untested | About 24 fixes in the same window, where a parser, plan or verdict crashed on or silently dropped an input its example tests never drew: a non-ASCII bearer token raising (#10098), a boolean YAML key dropped (#10316), a CRLF line appending a second block, an empty required set grading PASS | `k8s/roles/homelab-mcp/tests/test_safe_reads.py::test_bearer_token_valid_never_raises_and_accepts_only_the_exact_token`; `hosts/lib/tests/host_lib/test_ci_verdict_properties.py::test_a_cancelled_run_beside_a_decided_one_leaves_the_verdict_alone` | PARTIAL | Each Hypothesis property covers the one function it draws inputs for. `scripts/dev/fanout_lib/brief.py:PROPERTY_RULE` asks a pure-logic fix for one, and the fan-out reviewer reports a miss. No census selects the hazard by name: `def parse*` matched 3 of the 13 modules those fixes touched. Choosing the invariant to generate against stays a human call. |

## Reading the FULL/PARTIAL split

FULL means every incident shape the class survey recorded has a standing detector. PARTIAL
means at least one recorded incident is covered and at least one gap remains — either a named
instance with no detector, or a detector that proves less than the class's full hazard. No row
reads NONE: every class had at least one shippable detector once measured against the actual
tree, though class 5's stale-Secret-key instance has none and stays purely a human check within
an otherwise-PARTIAL row.

Three new detectors shipped with this page — `test_glob_census_non_vacuity.py` (a row of
`test_census_rows_suite.py` since #3407),
`test_no_root_anchored_rglob.py` (folded into `test_tracked_python_hazards.py` by #3108), and
the `fix-skeptic-pass-is-still-instructed` row of `test_census_rows_text.py`. Each was measured against the live tree before being
scoped, per the class-4 lesson this page itself documents: a detector that finds its subject
by pattern is only as good as the census behind it.

## How the classes moved over 60 days

**HISTORY — the 2026-12-02 read of master from 2026-10-03 to 2026-12-02.** It counted fix
commits by subject keyword, so the counts are approximate, and compared the first 30 days with
the last 30. Classes 5, 3 and 1 grew, from 9 to 28, 4 to 10 and 5 to 10 fixes. Classes 7, 6
and 4 held steady. Class 8 rose in November with the Kuma, Ansible and `deploy.sh` retirement
sweeps. With those sweeps excluded, stale-prose fixes still fell from 4.3 a day (November 1 to
18) to 0.9 a day after `scripts/dev/repo_guards.py` began printing removed names on
2026-11-19. That is a correlation, not proof. Host baseline alerts (AIDE, rkhunter,
logrotate) went from 1 fix to 19, nearly all from the Ubuntu 26.04 upgrade, which made them
one event and not a class.

## Class 2 and the retired fan-out red phase

**HISTORY — the operator retired fan-out's red phase on 2026-11-18.** The red phase was a
class 2 remedy for fan-out batches. Before the implementer ran, a separate session wrote one
failing test per stated behaviour from the issue text alone, and a gate proved each test
failed on the unchanged code. `fanout.py stats` over 741 review records showed the phase did
not pay for itself. It ran in 77 batches and took 32% of their spend. Its tests missed 198
of 462 fix hunks when the pipeline reverted each hunk on its own. Red batches ended
`needs-input` 36% of the time, against 24% for the 658 batches without the phase. Only
findings whose cited paths were all suite-covered Python got the phase, so the two groups
are different populations.
[DanielH2018/server#9042](https://github.com/DanielH2018/server/issues/9042) holds the
whole table.

The plain review keeps the class 2 check that every batch already ran.
`scripts/dev/fanout_lib/review/base_check.py` runs a PR's new tests with its code changes
taken out and tells the reviewer which still pass. Nothing proves that a batch's tests were
written before its fix. For a one-off proof that a test fails without its fix, run
`redproof <ref> <changed paths> -- <test>`.
