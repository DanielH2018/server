# `hosts/components/deploy-ui` — the host half of deploy.local (daniel-box)

`deploy-ui.service`, `User={{ sys_user }}`, cwd the primary checkout. `homelab-daniel-box` ships
it, with its in-flight panel. It serves the page
and API `k8s/roles/deploy-ui/` routes to. It reads the landing queue with `land.sh --status`
and the open PRs with `gh`. It starts no landing and no deploy: a landing starts from a
terminal or a session, and Flux applies every service. Its one write to a landing is
`cancel`. The page stays as the one browser view of landings in progress (operator
ruling). It also starts and stops the game servers, through the scale-only
`homelab-games` identity (ADR-0033).

## Trust

The daemon authenticates no person. Two gates stand in front of it, and each write also
carries the route's key; removing any of the three is a visible decision:

- ufw admits `deploy_ui_port` from the pod CIDR and both node IPs only, because flannel
  masquerades pod→LAN traffic to the sending node. The `ufw:` rules in `component.yml` declare
  them. ENFORCED: `hosts/lib/tests/host_baselines/test_deploy_ui_component.py`.
- Authelia `two_factor` gates `deploy.local`: `auth_tier: two_factor` on the `deploy-ui`
  containers_list entry, rendered into the authelia role's access_control rules.
  ENFORCED: `tests/services/authelia/test_authelia_access_tiers.py`.
- Every write needs the route's key. Traefik's `deploy-ui-key` middleware sets
  `X-Deploy-UI-Key` on each request after Authelia passes it, over any value the client sent
  (`k8s/roles/traefik/templates/config/livesync-gate.yml.j2`). The daemon compares it with its
  `deploy_ui_proxy_key` credential and refuses every write while that credential is missing
  (`hosts/components/deploy-ui/tests/test_deploy_ui_writes.py::test_a_write_without_a_loaded_key_is_flagged`).

Every POST also needs `X-Deploy-UI: 1` so a cross-site form cannot ride the Authelia cookie.
Reads need no key. The daemon's `homelab-games` token can change the replica count of the
Deployments `game_servers` lists and nothing else (ADR-0033).

## Turning it off

- To stop it on daniel-box for a while, run `sudo systemctl mask --now deploy-ui.service`
  (**operator-only**).
  To remove it, drop `deploy-ui` from `components:` in `hosts/daniel-box/package.yml`; the next
  package version stops it, and reconcile deletes its three ufw rules over two runs, because
  the arm deletes at most two in one run.
- Remove the `deploy-ui` entry from `containers_list` in `k8s/services.yml` and
  deploy, which drops the route (`k8s/roles/deploy-ui/`) and `deploy.local`.

## A new Python file needs `activate: "try-restart:deploy-ui.service"`, or the daemon keeps the old code

The host package applies it: a merge that changes this component reaches daniel-box when the
builder publishes the next `homelab-daniel-box`. dpkg only installs the files, so every Python
file entry in `component.yml` carries `activate: "try-restart:deploy-ui.service"`, and reconcile
restarts the daemon when one of them changed. A new Python file needs the same action, or the
daemon keeps running the old code (ENFORCED:
`hosts/lib/tests/host_baselines/test_deploy_ui_component.py::test_a_changed_python_file_restarts_the_daemon_is_clean`).
The HTML needs no action, because the daemon reads it on each request.

Tests: `uv run pytest hosts/components/deploy-ui/tests hosts/lib/tests/host_baselines/test_deploy_ui_component.py`.

## The page cancels, runs game actions and dismisses a row; the hold is cleared with `gh`, never from the page

The page's writes are `cancel`, the game actions, and `dismiss` and `restore` on a row
(*Needs attention*). Every write passes the same guard,
`hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_writes.py:write_allowed`: a POST
with the `X-Deploy-UI: 1` header, the route's key and a JSON body. A write the daemon cannot carry out answers
503. A cancel, a dismiss and a restore each write one logfmt line to the
daemon's stderr, which the unit's journal keeps under the tag `deploy-ui`
(`hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_writes.py:audit`). A `logger`
child would exit before journald tied its line to the unit, so `journalctl -u deploy-ui`
could miss it. The page shows
the hold as a gauge and gates no write on it: `land.sh` meets `DEPLOY_HOLD` on its own. A PR that bumps a forward-only pin
is refused before it merges
(`scripts/deploy_tools/tests/land_deploy/test_land_pin_gate.py::test_a_bump_is_refused_unless_deploy_hold_reads_none`).
Any other landing under the hold merges and ends `deploy-failed` with cause `promote-held`
(`scripts/deploy_tools/tests/promote/test_promote_land_wait.py::test_a_hold_set_before_the_merge_ends_the_wait_at_the_first_poll`).
The hold is cleared with `gh variable set DEPLOY_HOLD --body none`, never from this page.

The page asks before it cancels a landing, naming the PR, as it does before a game action
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_cancel_asks_first_and_posts_only_on_a_yes_is_flagged`).
A dismiss and a restore do not ask, because each undoes the other.
It shows a write's answer in words: the daemon's own sentence, or
`refused (<status>): <reason>` in red
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_write_answer_reads_as_words_not_a_status_and_json_is_clean`).
A request that fails before an answer arrives, as when the network drops, shows
`no answer: <error>` in the same red. The message does not say the action failed, because the
daemon may have carried it out before the connection dropped. The page then refreshes, and
does not send the write again
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_write_whose_request_fails_shows_the_error_in_red_and_is_not_retried_is_flagged`).

The page has no `land` button, by operator ruling; `docs/deploy/landing/landing-architecture.md` has the history.

## Rules for editing the daemon and the page

- A section added to the page sits inside a `section.panel`, or it draws unstyled (*Landing queue*).
- A panel reads the daemon's cached reads and adds no poll and no GitHub call (*Landing queue*, *Changes*).
- Only a `land` row is cancellable, and the daemon removes no landing record (*In flight*, *Landing queue*).
- A read that exits with a usage line is a lagging checkout, not a failure; the shared mapping owns it (*Landing queue*).

## In flight

The lock panel reads the git-tree lock only; the turn's locks are the *Landing queue*'s. The
unit passes its path in as
`DEPLOY_UI_TREE_LOCK`, and the panel lists no other lock file
(`hosts/components/deploy-ui/tests/test_deploy_ui_app.py::test_inflight_ignores_other_lock_files_in_the_tree_locks_directory_is_flagged`).
A missing file leaves `locks_watched` empty, which the page renders as its own state rather
than `free` (`hosts/components/deploy-ui/tests/test_deploy_ui_app.py::test_inflight_with_no_lock_files_says_so_is_flagged`).

Two sources, because neither alone says who holds what. One merged-stream `fuser` call over
the tree lock names the processes with the file OPEN. A process blocked on the lock has the
file open too, so fuser lists the waiter exactly like the holder (measured: a `flock`
holder and a `flock -w` waiter both appear). `/proc/locks` is the kernel's own table: a
granted flock per file, and a `->` line with a live pid for each process blocked on it.
The pid on a granted line can be dead when a `flock` child took the lock on an inherited
descriptor, so the holder comes from fuser and only the waiter from `/proc/locks`
(`hosts/components/deploy-ui/tests/test_deploy_ui_app.py::test_inflight_lists_the_tree_lock_holder_and_waiter_is_clean`).

`ps` with `ppid` folds each process family to one row carrying `locks` (held) and
`waiting_on`. A landing (`land.py`, its `uv run` wrapper and its children) is one `land`
row (`hosts/components/deploy-ui/tests/test_deploy_ui_reads.py::test_runs_fold_each_family_to_its_root_is_clean`).
A holder that is not a landing, such as `homelab-checkout-sync` on the tree lock, is a `lock`
row rather than nothing (`hosts/components/deploy-ui/tests/test_deploy_ui_reads.py::test_runs_bare_lock_holder_is_a_row_is_clean`).
A `grep` for a run is not a run (`hosts/components/deploy-ui/tests/test_deploy_ui_reads.py::test_runs_ignore_grep_shells_is_flagged`).
Neither is the daemon's own `land.sh --status` read, which lands nothing
(`hosts/components/deploy-ui/tests/test_deploy_ui_reads.py::test_runs_ignore_the_daemons_own_status_read_is_flagged`). fuser lists only processes whose `/proc/<pid>/fd` this
user can read; every landing here runs as `{{ sys_user }}`, the daemon's own user.

A landing row carries its PR's title. A landing merges its PR mid-run, which drops it from
`gh pr list`, so `_pr_title` reads the title with `gh pr view <n>` and caches it for the
daemon's life (`hosts/components/deploy-ui/tests/test_deploy_ui_app.py::test_inflight_landing_carries_its_pr_title_once_fetched_is_clean`).
A failed lookup leaves the title blank and is retried on the next poll; it
never makes the lock panel unavailable (`hosts/components/deploy-ui/tests/test_deploy_ui_app.py::test_inflight_title_lookup_failure_leaves_panel_up_is_flagged`).
The page links each PR number to its GitHub page (`hosts/components/deploy-ui/tests/test_deploy_ui_app.py::test_page_links_pr_numbers_to_github_is_clean`).

The *process* column names the script a row runs, not its interpreter, so
`uv run python scripts/deploy_tools/land.py --pr 1` reads `land.py`. The full command line is
the label's hover text, and the log shows as its file name
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_process_names_the_script_not_its_interpreter_is_clean`).

The queue table draws a landing's `log` and `cancel` on its own row, from the `land` row
with its PR number
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_queue_row_carries_its_landings_log_and_cancel_is_clean`).
The process table therefore repeats the queue, and the page folds it under *Locks and
processes*. It opens by itself for a row the queue lacks: a held lock, a missing lock file, a
process that is no landing, or a landing with no queue row, which is every landing while the
status read fails
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_the_process_table_opens_only_for_a_row_the_queue_lacks_is_flagged`).

Only a `land` row is cancellable (`hosts/components/deploy-ui/tests/test_deploy_ui_app.py::test_cancel_lock_row_is_flagged`).

The daemon runs outside the venv. The unit renders `DEPLOY_UI_TREE_LOCK` from
`hosts/vars.yml:server_git_tree_lock`.

## Landing queue

The *Landing queue* table follows the *Needs attention* block. *Recently finished landings*
sits under it, above *Changes*. land_lib owns every fact on it, and the daemon
asks for them with one read verb, `land.sh --status`, which prints one compact JSON object
(`scripts/deploy_tools/land_lib/land_status.py`). The verb reads each landing's state record, the
file `scripts/deploy_tools/land_lib/transitions.py` rewrites at each change of state, and
nothing on the table comes from a log sentence. The records sit in
`/run/lock/homelab-land-line/` on daniel-box, the turn host, and a landing on daniel-server
writes its record there through ssh, so the table shows the landings of both hosts. The verb
only reads, and off the turn host it refuses rather than print an empty queue
(`scripts/deploy_tools/tests/land/test_land_status.py::test_status_off_the_turn_host_refuses_rather_than_read_an_empty_line_is_flagged`).

`hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_states.py:StatusReader` runs the verb in the primary checkout
and caches one read for `hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_states.py:CACHE_S`, 5 s, so the in-flight panel, the Changes table and
the landing viewer share it
(`hosts/components/deploy-ui/tests/test_deploy_ui_states.py::test_one_status_read_answers_every_panel_within_its_cache_is_clean`).
On daniel-box the verb takes 0.22 to 0.35 s, nearly all of it spent importing land.py's
modules.
The read carries each state's `since`, and the daemon counts the time in a state from its own
clock, so a cached read does not stop the page's counters
(`hosts/components/deploy-ui/tests/test_deploy_ui_states.py::test_a_cached_read_still_counts_each_landings_time_in_state_is_clean`).
`/api/inflight` carries the read as `landings`, `turn`, `ended_prs` and `stages`. The page renders
the table from the in-flight poll, so it adds no request. Its GitHub calls are the cached PR
title and the master CI read below.

- **Each row** is one PR's newest record: its state, by the label `scripts/deploy_tools/land_lib/land_status.py:LABELS` gives it,
  the time in that state, the states it passed through, and its progress (`done`/`total`
  `what`).
  A landing in `yielded` also shows the record's `reason`, what it gave the turn back to wait
  for, such as the seconds to a quota's reset
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_stepped_out_landing_shows_what_it_waits_for_in_its_row_and_card_is_clean`).
  The *Changes* row and `probe.py landing` name it too. A waiting draft's record carries
  why it holds no `next` grant in the same field, which the page shows the same way. A
  record without the field reads as no reason.
  `LABELS` holds a label for every member of
  `scripts/deploy_tools/land_lib/core/landing_state.py:State`
  (`scripts/deploy_tools/tests/land/test_land_status.py::test_every_landing_state_has_a_label_is_clean`), and a state it does not know reads
  by its raw name (`scripts/deploy_tools/tests/land/test_land_status.py::test_a_state_this_code_does_not_know_reads_by_its_raw_name_is_flagged`).
  A record that names its verdict, or that is older than a day, is not shown, and a PR landed
  by two users shows the newer record
  (`scripts/deploy_tools/tests/land/test_land_status.py::test_the_newest_record_of_a_pr_wins_and_a_verdict_leaves_the_queue_is_flagged`).
  The daemon removes no record, because the directory is sticky. Each landing's record write
  removes its own user's records older than a day
  (`scripts/deploy_tools/tests/land/test_land_line.py::test_a_record_removes_this_users_records_left_over_a_day_ago_and_nothing_else`).
- **The order** is the landing that holds the turn, then each waiting landing with its
  position, then the landings that stepped out, then the rest
  (`scripts/deploy_tools/tests/land/test_land_status.py::test_landings_of_both_hosts_carry_state_progress_and_queue_is_clean`).
  The newest of `queued`, `holding`, `yielded`, `no-turn`, `rejoining` and `merged` in a
  record's history places it: `holding` holds the turn, `queued` waits and `yielded` stepped
  out. A landing in `ahead` keeps the place its `queued` gave it. The waiting rank by their
  place in the line, as the turn serves them (`scripts/deploy_tools/land_lib/core/queue_machine.py:order`):
  by the time each first asked, with a bulk landing ranked an hour behind its own.
  Each row carries `bulk`, read from the same place, so a bulk landing's drop in position
  has a visible cause
  (`scripts/deploy_tools/tests/land/test_land_lane.py::test_the_status_ranks_a_single_task_landing_before_an_older_bulk_one_and_marks_it`).
  The page adds `bulk lane` after the place in a bulk landing's row and card
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_bulk_landing_is_marked_in_its_row_and_card_is_clean`).
  A landing back from a step-out keeps its ticket, so it ranks above landings that entered `queued`
  before it (`scripts/deploy_tools/tests/land/test_land_status.py::test_waiting_landings_rank_by_their_ticket_in_the_line_is_clean`).
  A landing with no place, or a place the reader cannot read, ranks by the time it entered
  `queued` (`scripts/deploy_tools/tests/land/test_land_status.py::test_waiting_landings_rank_by_when_they_queued_then_the_stepped_out_is_clean`).
- **A landing that died** shows `died`, leaves the queue and sorts last. A record's pid
  belongs to the host that wrote it. A daniel-box landing is alive while its pid is in
  `/proc` (`scripts/deploy_tools/tests/land/test_land_status.py::test_a_landing_whose_process_is_gone_here_leaves_the_queue_is_flagged`).
  A daniel-server landing is alive while its `homelab-land-pr-<n>.lock` on daniel-box is
  held, because it holds that lock over ssh and daniel-box frees it once the heartbeat stops
  (`scripts/deploy_tools/land_lib/pr_lock.py`). A free PR lock does not prove it died: a
  landing goes on without the lock when it cannot take it or its ssh session ends. So that
  row shows `liveness unknown` (`alive: null`), leaves the numbered queue so it cannot push
  a live waiter down, and sorts between the live and the died
  (`scripts/deploy_tools/tests/land/test_land_status.py::test_a_landing_on_another_host_without_its_pr_lock_is_unknown_not_dead_is_flagged`).
  A record can stop short of its verdict, because the landing stops writing it after one
  failed ssh write (`scripts/deploy_tools/land_lib/transitions.py`). So the status read
  checks each such row against its host's verdict log, one ssh read per host
  (`scripts/deploy_tools/land_lib/record_endings.py:ended`). A row whose verdict was logged
  no earlier than its record's last state reads as ended, with that verdict and its `next`
  action
  (`scripts/deploy_tools/tests/land/test_land_status_endings.py::test_a_remote_landing_whose_verdict_is_logged_after_its_record_reads_ended_is_flagged`).
  An older logged verdict, or a host that does not answer, leaves it unknown
  (`scripts/deploy_tools/tests/land/test_land_status_endings.py::test_a_verdict_log_that_cannot_be_read_leaves_the_landing_unknown_is_flagged`).
- **Any user can create a file in the line's directory**, so the verb opens a record
  without following a link or blocking, reads only a regular file of at most
  `MAX_RECORD_BYTES`, and skips one that does not decode
  (`scripts/deploy_tools/tests/land/test_land_status.py::test_a_link_a_fifo_or_undecodable_bytes_at_a_records_name_is_skipped_is_flagged`).
- **The turn's locks** show above the table as gauges: the turn lock and the slots in use,
  both from `/proc/locks` through `flock.holder_pid` (`turn`;
  `scripts/deploy_tools/tests/land/test_land_status.py::test_turn_locks_count_the_slots_in_use_is_clean`).
- **The `next` grant** is the lock `homelab-land-next.lock`, and its holder is the live
  landing in `ahead`: a waiting draft whose batch's CI run started before its turn
  (`scripts/deploy_tools/land_lib/next_grant.py`). The lock's pid can be an ssh session's, so
  the state names the PR, and a held lock with no landing in `ahead` reads as held by no PR
  (`scripts/deploy_tools/tests/land/test_land_status.py::test_the_next_lock_names_the_landing_whose_run_started_ahead_is_clean`).
  `turn.batch` is the holder's record `tip.<uid>`: the PRs its run tests. It counts only
  while the PR it names holds the turn, because a dead holder's record stays behind
  (`scripts/deploy_tools/tests/land/test_land_status.py::test_a_free_next_lock_names_no_holder_and_a_stale_tip_no_batch_is_flagged`).
- **The pipeline view** sits between the gauges and the table. `scripts/deploy_tools/land_lib/land_status.py:STAGES` groups
  every state into one of four stages, before the turn, in the turn, after the merge and
  ended (`scripts/deploy_tools/tests/land/test_land_status.py::test_every_landing_state_is_in_exactly_one_stage_is_clean`).
  `/api/inflight` carries them as `stages`. Each stage carries `live`, false for the stage a
  landing is in once it names its verdict
  (`hosts/components/deploy-ui/tests/test_deploy_ui_states.py::test_only_the_stage_a_landing_with_a_verdict_is_in_reads_as_not_live_is_clean`).
  The page draws one lane per live stage, one row per state and a card per landing, and
  names no stage itself
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_the_pipeline_draws_a_lane_for_each_live_stage_and_names_none_itself_is_clean`).
  An ended landing is reached from *Recently finished landings* or the `ended` stage filter
  on *Changes*. The `ahead` row comes before `queued`, because
  `queue_machine` grants `next` only to the first-ranked place outside the holder's batch, so
  that landing takes the turn next. The holder's batch members show in a group with the holder's
  card, and the card of the `next` holder names the landing whose run it is stacked behind. A
  state no stage names gets a lane of its own, by its raw name
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_the_pipeline_shows_each_landing_in_its_stage_with_the_pair_overlapping_is_clean`).
  A lane draws only its occupied states, so a lane with no landing is its heading alone. A
  failed read draws no lane at all, only its `unavailable` line.
  `/api/inflight` carries the PR of each landing that ended within `ENDED_SHOWN_S` as
  `ended_prs`
  (`hosts/components/deploy-ui/tests/test_deploy_ui_states.py::test_the_inflight_read_names_the_pr_of_each_landing_that_ended_in_the_last_hour_is_clean`).
  The page reads it only to keep an ended landing's fold key while its PR is in it.
- **The CI jobs queued or running** show as a gauge of `queue_machine.JOB_CAP`, labelled
  `CI`. Its `title` says the count is jobs queued or running against the cap, because a count
  past the cap is jobs waiting in GitHub's queue, and the daemon makes no GitHub call for them
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_the_pipeline_gauges_the_ci_jobs_in_flight_against_the_cap_is_clean`). A landing that asks for the `next` grant counts the jobs
  (`scripts/deploy_tools/land_lib/next_grant.py:jobs_in_flight`) and writes the count beside
  the line as `jobs.<uid>`. The file's mtime is when the count was read
  (`scripts/deploy_tools/tests/land_merge/test_land_batch_ahead.py::test_the_jobs_in_flight_are_written_beside_the_line_for_the_deploy_ui`).
  `turn.jobs` is the newest count
  (`scripts/deploy_tools/tests/land/test_land_status.py::test_the_ci_jobs_in_flight_are_the_newest_count_against_the_cap_is_clean`).
  A count older than `line.FRESH_S` reads `stale`, because no landing writes one while none
  asks for the grant
  (`scripts/deploy_tools/tests/land/test_land_status.py::test_a_ci_jobs_count_older_than_the_lines_freshness_reads_stale_is_flagged`).
  The slots gauge and the jobs gauge turn yellow at the cap, and the count reads red past it
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_gauge_at_its_cap_warns_and_one_past_it_reads_as_a_failure_is_flagged`).
  A stale count is no alarm, however far past the cap: the page draws it muted, with its
  age (`45/20 jobs`, `read 14m ago`) and no bar. It shows `not counted` when no landing has
  written one
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_stale_or_missing_ci_jobs_count_says_so_on_its_gauge_is_flagged`).
- **The deploy hold and master CI** show as two more gauges, because they decide a landing
  after its merge. `hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_gates.py:GateReader`
  reads both once per `hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_gates.py:CACHE_S`
  for every open tab, and `/api/inflight` carries them as `gates`
  (`hosts/components/deploy-ui/tests/test_deploy_ui_gates.py::test_one_read_answers_the_hold_from_prometheus_and_master_ci_from_gh_is_clean`).
  The hold costs no GitHub call: monitor-bridge's deploy-pipeline exporter keeps
  `DEPLOY_HOLD` in Prometheus as `homelab_deploy_hold_active` and its age
  (`k8s/roles/monitor-bridge/files/deploy_pipeline.py`), and the daemon queries the LAN route
  the unit names in `DEPLOY_UI_PROM`. The gauge lags the variable by one exporter cycle and
  one scrape. Nothing keeps master CI, so that is one `gh run list` a read, 60 an hour while
  a tab is open, reduced by `hosts/lib/ci_verdict.py:ci_state` as `probe.py landing` reduces
  it. A gate that cannot be read shows `not read` on its own gauge and leaves the other
  (`hosts/components/deploy-ui/tests/test_deploy_ui_gates.py::test_a_failed_hold_read_is_named_and_leaves_master_ci_is_flagged`,
  `hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_the_hold_and_master_ci_show_as_gauges_and_a_failed_read_says_so_is_flagged`).
- **A read that fails** sets `landings_unavailable`, which the page shows in red, with
  `turn` null and no gauge, and leaves the rest of the panel up, because `cancel` reads the
  panel for its pids
  (`hosts/components/deploy-ui/tests/test_deploy_ui_states.py::test_a_failed_status_read_is_named_and_leaves_the_runs_up_is_flagged`,
  `hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_failed_status_read_shows_its_reason_and_no_lock_gauges_is_flagged`).
  A record the verb cannot read is counted in `landings_unavailable`,
  and the other rows still show
  (`scripts/deploy_tools/tests/land/test_land_status.py::test_an_unreadable_record_is_named_and_the_others_still_show_is_flagged`).
  A landing writes its record at mode 0644 whatever its umask, so the daemon's user can read
  a record another user leaves
  (`scripts/deploy_tools/tests/land/test_land_line.py::test_every_user_can_read_a_place_and_a_record_whatever_the_writers_umask`).
- **A checkout that lags the daemon** is a note, not a failure. The host package restarts
  the daemon on new code, and `homelab-checkout-sync` pulls master into the primary checkout
  on its own timer, so for up to one sync interval the daemon can call a verb the
  checkout's code does not have yet. A read that exits 64 with a `usage:` line sets `landings_lagging`, which the page
  shows as a plain note that the checkout has not synced the code this daemon calls and
  that the panel fills in at the next `homelab-checkout-sync`, with no "no landings in
  flight" line beneath it. Every other exit still sets `landings_unavailable`
  (`hosts/components/deploy-ui/tests/test_deploy_ui_states.py::test_a_checkout_without_the_status_verb_is_named_lagging_not_unavailable_is_flagged`,
  `hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_lagging_checkout_is_a_note_not_a_failure_or_an_empty_queue_is_flagged`).
  `hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_reads.py:UsageErrors` owns the
  mapping, and `App._out` calls it for every command, so every read gets it without a copy.
  A command's usage error reads as a lag only for
  `hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_reads.py:LAG_GRACE_S`, which is
  longer than one checkout-sync interval. Past it, the checkout is ahead of the daemon, the
  daemon builds a wrong argv, or checkout-sync is parked, so the read sets
  `landings_unavailable` with the usage line. An answer from the command resets the clock
  (`hosts/components/deploy-ui/tests/test_deploy_ui_reads.py::test_a_usage_error_past_a_checkout_sync_is_unavailable_not_a_lag_is_flagged`).
  The package apply and the checkout sync stay on separate timers (operator ruling).
  A verb the checkout has but whose print lacks a key the daemon reads is a lag too, and it
  exits 0. Each key added to the read after `promotion_causes` (`promotion`, `regraded_by`,
  `merged_at`, `soak_causes`, a `next` action's `by_hand`, a landing's `bulk`) therefore reads, while absent, as the
  value that keeps every flag on
  *Needs attention*, and the panel stays up
  (`hosts/components/deploy-ui/tests/test_deploy_ui_states.py::test_a_status_from_a_checkout_older_than_the_daemon_reads_and_keeps_every_flag_is_clean`).
- A daniel-box landing's row links its log, joined to its `land` row by PR number: the record's
  pid is the landing's python, and the `land` row's is its family root.

`test_deploy_ui_page_js.py` runs the page's own script under node against a stubbed DOM, so
it tests the code the browser loads; it skips where node is absent
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_queue_renders_the_daemons_order_with_each_landings_place_is_clean`).
Every table shows elapsed time in its two largest units: `54m 03s` under an hour, `2h 05m`
from an hour and `4d 21h` from a day
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_elapsed_reads_in_its_two_largest_units_is_clean`).
On a phone every table draws each row as a block. A phone is a window at most 700 px wide, or at
most 960 px wide and 500 px tall, which is a phone held sideways. The title cell (`td.w`) takes a line of its own, the other cells sit beside one another, and a cell whose
meaning came from its column header carries the header's words in `data-l`
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_narrow_screen_gets_the_title_on_its_own_line_and_each_cell_named_is_clean`).
There a button is at least 32 px tall, the row's fold button sits in the row's corner away from
`cancel`, and a cell with no value draws no label
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_phone.py::test_a_phone_shows_every_row_whole_with_buttons_a_finger_can_hit_is_clean`).
A phone has no hover and hides the table's header. So the stylesheet writes a value's tooltip
after the value, and *Changes* carries its three sorts as buttons beside the host toggles
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_phone.py::test_a_phone_reaches_the_sorts_and_the_text_a_mouse_would_hover_for_is_clean`).
That test file lays the page out in a real Chrome and skips where none is installed.
The page draws each section as a `section.panel`: a raised, rounded block whose heading
carries a marker in the section's own colour (`--accent`). A section added outside a panel
draws unstyled on the page background, so a test holds every `h2` inside one
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_every_section_heading_sits_in_a_panel_is_clean`).
The *Needs attention* block is the one exception: it styles itself, tinted red while it
lists a change and one quiet line while it lists none.
The stylesheet opens every label, value, button and table cell with a capital, so a word its
source sends in lower case, such as a verdict or a stage, needs no change there. A host's
name and a cell that opens with code keep their own case. A first letter cannot carry the
rest, so the script's `word` renders a value the daemon sends: `ci` and `pr` as whole words
read `CI` and `PR`, and a batch phase, the state of a *Changes* row with no verdict, opens each
hyphenated part with a capital, so `ci-fix` reads `CI-Fix`. A verdict keeps its form past the
first letter, `Deploy-failed`, apart from its initialisms, `PR-CI-red`, in *Changes*, *Needs
attention* and *Recently finished landings*
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_a_batch_phase_reads_ci_as_capitals_and_a_verdict_keeps_its_form_is_clean`).
`word` holds initialisms only, never a list of state names. A verdict pill is one token and
stays on one line, so a narrow cell widens rather than break it at a hyphen
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_a_verdict_pill_keeps_its_hyphenated_text_on_one_line_is_clean`).
A status strip under the title states the page in one line and stays in view while the page
scrolls: the count of landings in flight, the count of changes that need someone, the deploy
hold, master CI, and the age of the queue read. The age reads `stale, read 75s ago` once
three refreshes at the page's rate (*Usage count*) have missed, because a stalled poll otherwise looks like a quiet queue. The strip
makes no read of its own: it draws from the bodies the queue and *Changes* polls returned
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_the_status_strip_states_the_page_and_says_when_its_read_is_stale_is_clean`).
It reads `queue not read` when the landing read fails, in red, and when it lags, in yellow
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_the_status_strip_says_a_lagging_queue_is_not_read_as_a_note_is_flagged`).
It reads `attention not read` when the *Changes* read fails, and when no row is flagged while a
source of the rows is unread (*Needs attention*)
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_an_unread_source_is_named_and_never_reads_as_all_clear_is_flagged`).
Each queue row draws a track with one segment per stage the daemon sends, the stage that is
not `live` included, so a landing in flight shows its verdict still ahead. The stages before
the landing's own are filled, its own is lit, and it is red for a landing that died. A state
no stage names draws no track
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_a_queue_row_shows_how_far_through_the_stages_its_landing_is_is_clean`).
A viewer can minimize each section, each queue row, each pipeline card, each *Changes* row,
the gauges and the pipeline's lanes. A landing starts open. A minimized queue row shows its PR,
its place in the queue, its state and its time in state
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_a_minimized_queue_row_keeps_its_place_and_time_in_state_is_clean`),
and a minimized pipeline card shows its PR. A section's
heading holds a `button`, so a click, Enter or Space folds the section to its heading, and the
*Needs attention* block to its count and its note on unread sources. The button's `aria-expanded` says whether the section is
open
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_a_section_heading_folds_from_a_button_that_reports_its_state_is_clean`).
A queue row's last button folds the row. `expand all` and `minimize all` open or fold every
row, and sit together above the table at its right, the side of the fold column. They sit
outside the table because a narrow screen hides the table's header. `hide the gauges` and
`hide the pipeline` sit together under the pipeline view. Each pair is a group of the page's
quiet `plain` pill buttons, labelled `rows` and `view`, and wraps inside the panel
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_the_view_and_row_controls_are_pill_buttons_in_two_groups_is_clean`).
*Changes* carries the same `rows` pair above its table, for the rows it shows. Every other
text control is a `plain` pill too: `show all N` in *Recently finished landings*, the count
line's `show` and `clear filters and sort` in *Changes*, and the console's `close`. The page
has no bare-text button
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_every_text_control_is_a_pill_button_and_changes_rows_fold_both_ways_is_clean`). The page keeps what is minimized in
`localStorage` under `deploy-ui:folded`, per viewer, and forgets a row once its landing leaves
the queue, and a *Changes* row once its change leaves the table. A queue row and its pipeline
card share one key, so minimizing one minimizes the other. A minimized section is still polled, so the status strip stays current
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_a_landing_is_open_until_minimized_and_the_pipeline_until_hidden_is_clean`).
*Recently finished landings* starts minimized, and every other section starts open. The
store lists minimized keys, so it cannot tell an untouched section from an opened one on its
own: the page writes `shown:sec-finished` while a viewer has the section open, and reads it
folded when neither that marker nor `sec-finished` is stored
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_finished_landings_start_minimized_until_the_viewer_opens_them_is_clean`).
Its heading counts the finished landings its rows hold, `5 ended`, and reads `not read` when
the read fails
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_the_finished_heading_counts_the_landings_its_rows_hold_is_clean`).
The page drops every stored `open:` key when it reads the store, because such a key cannot tell
a viewer's minimize from the default, so each landing comes up open
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_a_stored_expanded_landing_from_the_minimized_default_is_dropped_is_flagged`).
A time in a state turns yellow past that state's usual length and red past twice it, in the
queue, the pipeline cards and *Changes*, and its tooltip names the length. No reader keeps a
state's expected length, so the daemon measures it
(`hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_ages.py:usual`). Each status read
names the states every live landing passed, and every landing that ended within the records'
24 hours. The usual length is the 90th percentile of the newest 50 passages, never under a
minute, and a state with fewer than five passages in the read is not coloured. The daemon keeps
nothing between reads, so a restart changes no colour
(`hosts/components/deploy-ui/tests/test_deploy_ui_ages.py::test_a_state_reads_its_high_percentile_once_enough_passages_are_read_is_clean`,
`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_a_time_past_its_states_usual_length_is_coloured_is_clean`).
`probe.py landing` carries `landings` and `turn` from the same read, and prints one line per
landing (`scripts/diagnostics/probe_lib/landing_blockers.py:queue_line`).

## Changes

The *Changes* table shows one row for each open change, keyed by its PR, or by its fan-out
batch before the batch has a PR. Each row names its stage, its state within the stage, the
time in that state and what it waits on. `/api/changes` carries the rows, and
`hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_changes.py:change_rows` is the one mapping from the sources to
a stage (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_batch_its_pr_and_its_landing_are_one_row_in_the_landing_stage_is_clean`).
Each stage's state comes from the tool that owns it:

- **Implementation and review:** the batch's running phase, which the review pipeline writes to
  `.fanout/phase`. `fanout.py board` reads it with the unit's state, one read per host and
  no GitHub call (`scripts/dev/fanout_lib/batch_board.py:board`).
- **Waiting to land:** the PR's draft flag and CI, from the open PR list the daemon caches for
  60 seconds (`hosts/components/deploy-ui/files/deploy_ui.py:App.open_prs`). The view adds no
  GitHub call. Each row carries the PR's branch, or its batch's branch once the PR has left
  the list. Where what a change waits on names a PR, the cell shows that PR's link and
  keeps the sentence as its tooltip. The batch cell shows the batch's issue numbers, with its host and
  state as the tooltip.
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_a_changes_row_names_its_branch_and_folds_to_its_pr_and_state_is_clean`)
- **Landing and deploying:** the landing's state record, split at the merge.
- **Ended:** the record's verdict, and what the change waits on from the record's `next`
  action. Every landing writes its record on daniel-box, so a daniel-server landing names its
  next action as a daniel-box one does
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_an_ended_landing_names_the_next_action_its_record_gives_is_clean`).
  A merged change whose `next` is `done` shows its verdict for
  `hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_changes.py:FINISHED_S`, and any
  other verdict for the records' window.

The newest source decides a change's stage. A live landing beats a running batch, because a
review batch's unit stays active through its own landing. A running batch beats a verdict
older than its phase, because the pipeline resumes the implementer after some verdicts.

The landing states and the `next` actions come from the `land.sh --status` read. A landing
in the *after the merge* stage of the pipeline view's `STAGES` is deploying, which the read
marks as `merged`, and every state before it is landing
(`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_landing_past_its_merge_is_in_the_deploying_stage_is_clean`).
The read names each `next` action's words, from
`scripts/deploy_tools/land_lib/outcome.py:NEXT_LABELS`
(`scripts/deploy_tools/tests/land/test_land_status.py::test_every_verdict_has_a_hint_and_every_next_action_a_label_is_clean`).
The daemon cannot import fanout_lib, so the review phase is a copy: the literal the review
pipeline writes, which the fan-out's own tests assert
(`scripts/dev/tests/fanout_review/test_fanout_review_second_round.py::test_a_medium_leftover_gets_a_second_fix_and_delta_review_that_can_clear_it`).
The batch states are shown as `fanout.py board` names them, and the daemon branches only on its
`running` and `throttled` fields. The page renders the names the daemon sends and holds no list of its own.
A running batch the board names `throttled`, stalled over its MemoryHigh, keeps its stage, reads
`throttled`, waits on the board's note, which names the memory and pressure it was judged on, and
needs an action
(`hosts/components/deploy-ui/tests/test_deploy_ui_changes_throttled.py::test_a_batch_stalled_over_its_memory_high_needs_an_action_is_flagged`).
A board from a checkout without the field reads as not throttled.

`hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_change_view.py:ChangeView` does the
reads, and takes a row's `dismiss` and `restore` (*Needs attention*). It runs `fanout.py board` in the primary checkout here, and over ssh on each host in
`DEPLOY_UI_FANOUT_REMOTES`, because an orchestrator keeps its run manifests in its own home. It
caches the batches for `board_cache_s`, so every open tab shares one read. A read that fails
is named in `batches_unavailable` and leaves the rows the other sources give, with their batch
column blank
(`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_failed_batch_read_is_named_and_leaves_the_pr_row_is_flagged`).
A host that does not answer for its batches is named the same way, and blanks the batch state
of its rows. A host whose checkout does not have the `board` verb yet is named in
`batches_lagging` instead, as on the *Landing queue*
(`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_checkout_without_the_board_verb_is_named_lagging_not_unavailable_is_flagged`).
A batch that stopped more than a day ago with no open PR and no landing is not shown. A merge
drops a PR from the PR list, so the daemon remembers each branch's PR for its life.
A row whose PR the list does not hold takes its title from the titles the in-flight panel
fetched. For a row that still has none, the view asks `App._pr_title` for one title a read
(`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_landed_change_the_pr_list_dropped_gets_its_title_and_needs_nothing_is_clean`).

### Needs attention

The block under the page's title lists the changes that stand still until someone acts, from
the rows `/api/changes` already carries, so it adds no poll. A row names its PR, or its batch
when it has no PR yet, as a throttled batch usually does
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_batch_with_no_pr_that_needs_an_action_is_named_by_its_batch_is_flagged`).
`hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_changes.py:Place` carries the
ruling as `needs_action`, and the page only filters on it
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_only_the_changes_that_need_an_action_are_listed_for_attention_is_flagged`):

- an ended landing whose record's `next` action is not a finished one
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_an_ended_landing_names_the_next_action_its_record_gives_is_clean`).
  A record written before land_lib recorded `cause`, `tags` and `next` names none of them,
  and its row needs an action when its verdict's tone is bad
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_record_that_names_no_next_action_is_ruled_by_its_verdicts_tone_is_flagged`).
  Such a row is settled by no later deploy below, because each rule reads a field it lacks.
  An empty `cause` alone does not mark an old record: a `settled`, `unhealthy` or `ci-red`
  landing can carry none.
  A landing that a signal or an exception ended before its verdict records `aborted`. Its
  `next` is `rerun` when its PR had merged, because nothing graded the deploy. It is empty
  before the merge, so a landing the operator cancels there needs nothing
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_landing_that_died_after_its_merge_waits_on_a_rerun_is_flagged`).
  A re-run stopped before it read whether its PR had merged writes no record, so the row keeps
  the earlier landing's `next`
  (`scripts/deploy_tools/tests/land/test_land_status_endings.py::test_a_rerun_stopped_at_its_first_read_leaves_the_earlier_ending_standing`);
- a landing that died, or whose liveness is unknown;
- a running batch throttled over its MemoryHigh;
- an open PR whose CI failed.

An ended landing stops needing an action once its PR is out of reach of a fix or a re-run,
whatever its last verdict said:

- **Closed without merging.** The view asks GitHub how a flagged PR left the open list, with
  one `gh pr view` per PR and at most
  `hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_change_view.py:LEFT_LOOKUPS` a read.
  It remembers a merge for the daemon's life. It remembers a close only for the landing it asked
  about, because a closed PR can be reopened and landed again. When a newer landing of the PR
  ends and needs an action, the view asks again
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_reopened_pr_is_asked_about_again_once_a_newer_landing_fails_is_flagged`).

A merged PR's landing also stops needing an action once a later deploy settled it.
`hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_changes.py:_settled_later` holds
the four rules, and each matches a fact `land.sh --status` exports, so the daemon copies no
cause, verdict or `next` token. `prod`'s side comes from one typed reading,
`hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_gates.py:Prod`. The deploy-pipeline
exporter gives the age of the oldest green master commit `prod` lacks, as
`homelab_deploy_unpromoted_age_seconds`, which the gate read takes from Prometheus beside the
hold. Every commit that went green before that one is in `prod`.
The age runs to the exporter's cycle, not to the scrape or the daemon's read, because every
scrape until the next cycle re-reads the same body. So the gate read also takes
`homelab_deploy_read_timestamp_seconds`, the cycle's own time, and `prod` holds what went green
before that time less the age
(`hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_gates.py:Hold`). A commit that
went green after the cycle is never held, so a row it would settle keeps its flag until the
next cycle reads it
(`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_commit_that_went_green_after_the_exporters_last_cycle_is_not_held_by_prod_is_flagged`).
An exporter that serves the age without its time reads as no reading, which keeps every flag
(`hosts/components/deploy-ui/tests/test_deploy_ui_gates.py::test_an_unpromoted_age_without_its_read_time_reads_as_no_reading_is_flagged`).

- **Its one open action was the promotion of its green merge commit, and `prod` holds every
  master commit that was green when the landing ended.** The record's `cause` is in the
  read's `promotion_causes`: `deploy-failed` under a held promotion, or `deferred` after a
  promotion wait that timed out. A later promotion deploys all of master, so a landing that
  ended before the oldest commit `prod` lacks went green is covered
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_closed_pr_and_a_merged_one_prod_holds_need_nothing_is_clean`).
  A landing that ended after it keeps its flag, as does every row while the gauge cannot be
  read
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_merged_pr_prod_does_not_hold_yet_still_needs_its_action_is_flagged`).
  The rule compares against the landing's end, not against zero, because `prod` trails
  master by a minute or more after every merge, and a rule that waited for no lag at all
  would re-flag every older row at each merge
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_merge_awaiting_its_own_promotion_does_not_reflag_an_older_change_is_clean`).
- **It waits on master CI or the hold to clear, and `prod` holds a green commit pushed
  after the landing's merge.** The record's `next` action is one the read marks `promotion`.
  A `ci-red` landing's merge commit never went green, so the rule above would clear it while
  master is still red. Master is linear, so a commit pushed after the merge contains it. The
  read's `merged_at` is when the landing first entered a state after the merge
  (`scripts/deploy_tools/land_lib/land_status.py:Record`). The gate read's one
  `gh run list` lists the newest
  `hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_gates.py:GREEN_PAGE` master CI
  runs, and gives each run that passed as its push time and the time it went green. The rule
  orders commits by push time, because runs finish out of order and a re-run keeps its push
  time. A row clears once a run pushed after `merged_at` went green before the oldest commit
  `prod` lacks did
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_merged_ci_red_pr_clears_once_prod_holds_a_green_commit_pushed_after_its_merge_is_clean`).
  It keeps its flag while no listed commit pushed after the merge went green, and while each
  that did is not yet in `prod`. An older commit whose run goes green after the landing
  ended does not clear it
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_merged_ci_red_pr_keeps_its_flag_until_prod_holds_a_green_commit_pushed_after_it_is_flagged`).
  A later merge awaiting its own promotion does not re-flag a cleared row, because the older
  green commit `prod` holds is still on the page
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_later_merge_awaiting_its_promotion_does_not_reflag_a_cleared_ci_red_pr_is_clean`).
  Once `prod` lags by more than a page of runs, the row keeps its flag.
  A `ci-red` landing with cause `own-red` turned master red itself, and its `next` is a fix,
  so no promotion settles it.
- **Its soak failed, and `last-good` names a commit pushed after its merge while no hold
  stands.** The record's `cause` is in the read's `soak_causes`: `deploy-failed` with cause
  `soak-failed`, whose `next` is the operator. `promote` moves `last-good` only after a soak
  passes, so `last-good` past the merge commit means a later soak passed on a master that
  contains it. The deploy-pipeline exporter reads `last-good` beside `prod`, and serves the
  push time of its commit as `homelab_deploy_last_good_pushed_timestamp_seconds`, which the
  gate read takes from Prometheus with the hold. A row clears once that push time is after
  `merged_at`
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes_soak.py::test_a_merged_failed_soak_clears_once_last_good_passes_its_merge_is_clean`).
  `prod` alone never clears it, because `prod` holds the merge commit from the moment the
  soak fails. A `last-good` pushed before the merge, a hold that still stands, and a gauge
  with no series each keep the flag
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes_soak.py::test_a_merged_failed_soak_keeps_its_flag_until_last_good_passes_its_merge_is_flagged`).
  A soak that passes on the merge commit itself may not clear it, because GitHub can date
  that commit's push before `merged_at`; the row then waits for a later commit to soak.
- **A later landing that gated every one of its tags ended with the verdict that regrades
  it.** The read's `regraded_by` maps `unhealthy` to `settled`. The later landing's tags must
  cover the record's, and a record with no tags is never regraded
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_merged_unhealthy_pr_clears_once_a_later_landing_of_its_tags_settles_is_clean`).
- **Every other verdict of a merged PR keeps its flag** for the records' window, because a
  promotion does not settle it. `unhealthy` is graded after the promotion
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_merged_pr_that_came_up_unhealthy_keeps_its_flag_though_prod_holds_it_is_flagged`),
  and so are a secret to apply by hand, a host's updater that is not due and a host package
  the builder has not published. Nothing the daemon can read cheaply says such a change is
  healthy or applied, so the row shows its age until a later landing of the PR replaces it.
  An apply by hand is the one the operator can clear, by the row's `dismiss` below.
- **Landed again.** The status read keeps a PR's newest record, so a later landing replaces
  the verdict.

A row whose open action is an apply by hand carries `dismiss`, in *Needs attention* and in
*Changes*, because no read can see that the apply ran (operator ruling, 2026-12-04). The
daemon decides which rows carry it from the `by_hand` flag `land.sh --status` gives each
`next` action, `scripts/deploy_tools/land_lib/land_status.py:NextAction`, so neither the
page nor the daemon names a verdict. Pressing it states that the operator did the apply. The
row leaves *Needs attention* with `needs_action` false, and stays in *Changes*, not
`finished`, with the time it was dismissed and a `restore` that flags it again
(`hosts/components/deploy-ui/tests/test_deploy_ui_dismissals.py::test_a_dismissed_row_needs_nothing_and_stays_until_restored_is_clean`,
`hosts/components/deploy-ui/tests/test_deploy_ui_dismissals.py::test_a_by_hand_row_carries_dismiss_and_a_dismissed_one_restore_is_clean`).
The daemon takes a dismiss only for a key that a row of its last `/api/changes` read
carried as `dismiss`, so the rows alone decide which landings are dismissable. It refuses
any other key with 409, such as the key of a by-hand landing whose PR was closed without
merging
(`hosts/components/deploy-ui/tests/test_deploy_ui_dismissals.py::test_only_a_landing_waiting_on_an_apply_by_hand_is_dismissed_is_flagged`,
`hosts/components/deploy-ui/tests/test_deploy_ui_dismissals.py::test_a_dismiss_for_a_row_that_carries_none_is_refused_is_flagged`).

- **The daemon keeps each dismissal, not the browser,** so every viewer sees it. It lives
  in `dismissed.json` in the daemon's state dir (`~/.local/state/deploy-ui`), which a restart keeps
  (`hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_dismissals.py:Dismissals`,
  `hosts/components/deploy-ui/tests/test_deploy_ui_dismissals.py::test_a_dismissal_survives_a_daemon_restart_is_clean`).
  A dismissal it cannot store, or cannot check because the status read failed, answers 503
  and leaves the flag
  (`hosts/components/deploy-ui/tests/test_deploy_ui_dismissals.py::test_a_dismissal_the_daemon_cannot_store_is_refused_is_flagged`,
  `hosts/components/deploy-ui/tests/test_deploy_ui_dismissals.py::test_a_failed_status_read_drops_no_dismissal_is_flagged`).
- **A dismissal is keyed to the landing, not the PR.** The key is the record's PR, host and
  the time it named its verdict (`hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_states.py:Ended.landing`),
  so a later landing of the PR is a new row and shows its flag. The daemon drops a dismissal
  once its landing leaves a status read that read every record. A failed or partial read
  drops none
  (`hosts/components/deploy-ui/tests/test_deploy_ui_dismissals.py::test_a_later_landing_of_the_same_pr_shows_its_flag_again_is_flagged`,
  `hosts/components/deploy-ui/tests/test_deploy_ui_dismissals.py::test_a_failed_status_read_drops_no_dismissal_is_flagged`,
  `hosts/components/deploy-ui/tests/test_deploy_ui_dismissals.py::test_a_partial_status_read_drops_no_dismissal_is_flagged`).
  A drop the daemon cannot write is named in `dismissals_unavailable`, and the rows still
  read the dismissals the file holds
  (`hosts/components/deploy-ui/tests/test_deploy_ui_dismissals.py::test_a_prune_the_daemon_cannot_write_is_named_is_flagged`).
- **A file the daemon cannot read blanks nothing:** every row keeps its flag, and
  `/api/changes` names the failure in `dismissals_unavailable`
  (`hosts/components/deploy-ui/tests/test_deploy_ui_dismissals.py::test_an_unreadable_store_keeps_every_flag_is_flagged`).
- **A dismissal changes what the page shows and nothing else.** No landing code reads the
  file, and it edits no state record, verdict or verdict log. A press makes no GitHub call
  when the key is in the rows the daemon last built, and answers 503 while the cached
  `land.sh --status` read fails. A key those rows lack, as after a restart before any poll,
  rebuilds the rows once with the reads a poll makes, then is taken or refused
  (`hosts/components/deploy-ui/tests/test_deploy_ui_dismissals.py::test_a_dismiss_before_any_changes_read_is_taken_is_clean`).

With no such row the block reads `nothing needs you`, but only when the PRs, the landings and
the batches were all read. While one of them is unavailable or lagging, a yellow note says that
what needs attention may be incomplete and names the unread sources. The note stands in place
of the green line, or below the table when rows are flagged, and folding the block leaves it
visible
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_an_unread_source_is_named_and_never_reads_as_all_clear_is_flagged`).
An unread dismissal file or gate adds no note, because it keeps every flag. While the Changes
read fails the block says that what needs attention is unknown. An ended row carries its verdict's `tone` from
`scripts/deploy_tools/land_lib/outcome.py:HINTS`, and *Changes* colours the verdict by it.

### Filtering and sorting the Changes table

The page filters and sorts the rows it already has, so the controls add no poll and no GitHub
call. `/api/changes` carries the stage names in the order of
`hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_changes.py:Stage` as `stages`, and
the page draws one toggle per stage from them
(`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_the_changes_payload_names_every_stage_in_the_pipelines_order_is_clean`).
`viewChanges` in `files/deploy_ui.html` is the one pure function of the rows and the
selection:

- A stage toggle keeps the rows in that stage
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_stage_filter_keeps_only_that_stages_rows_is_clean`).
  A host toggle keeps the rows whose batch ran on that host, or the rows with no batch
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_host_filter_keeps_that_hosts_batches_or_the_rows_with_none_is_clean`).
  `/api/changes` names the hosts the daemon reads batches from as `hosts`, and the page draws
  a toggle for each, with or without a row
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_the_changes_payload_names_the_host_the_daemon_reads_batches_from_is_clean`).
- A row whose landing ended and needs nothing more carries `finished`, and the table leaves
  it out until the count line's `show` control or a toggle on its own stage asks for it
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_finished_change_shows_only_when_asked_for_is_flagged`).
  The count line names the finished rows that the other filters would show, and its control
  shows or hides them. While a toggle on their own stage shows them, the control changes
  nothing, so the line names no hidden row and carries no control
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_layout.py::test_the_count_line_names_no_hidden_finished_row_while_a_filter_shows_them_is_flagged`).
- The text box matches the PR number, the title and the batch id, ignoring case
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_text_filter_matches_pr_number_title_and_batch_id_is_clean`).
- A click on the *change*, *stage* or *in state* header, or a tap on its button on a phone,
  sorts by it, and a second one reverses it. The stage sort follows `Stage`'s order
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_the_stage_sort_follows_the_pipeline_not_the_alphabet_is_clean`).
  A row with no value for the key, such as no time in its state, sorts last in either
  direction
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_the_in_state_sort_puts_a_row_with_no_time_last_both_ways_is_clean`).
- The page keeps the selection in `localStorage` under `deploy-ui:changes` and applies it at
  every render, so it survives a refresh and a reload. A saved stage the server does not
  send is ignored, and a malformed saved value falls back to the default
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_a_saved_stage_the_server_no_longer_sends_is_ignored_is_flagged`).
- A line above the table says how many rows are shown of how many. While any filter or sort
  is set, it carries one control that clears them all and restores the server's order
  (`hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_the_table_says_how_many_rows_it_shows_and_offers_one_clear_is_clean`).

## Landing logs

The page shows any landing's log: a "log" button on each `land` row in
flight, and on each row of *Recently finished landings*. The viewer parses the log into its
`== arm` and `== <n>/<of>` stages and its `VERDICT:` line. `parse_landing` in
`files/deploy_ui_lib/deploy_ui_reads.py` does the parsing, so the page only renders it, and a
run of identical lines (a wait's poll line) folds into one with a count.

The viewer carries a tab for each landing in flight, and `[` and `]` cycle through them, so
switching logs never means scrolling back to the in-flight table. Clicking a step box that has
started opens its stage and scrolls the log to it, and stops follow mode so a live landing's
next poll does not scroll it away. *Recently finished landings*
shows the newest five, with a toggle to show all of them. The page keeps that choice in the
browser's `localStorage`, per viewer, and defaults to five shown when storage is blocked.

The page names a log by file name, never by path, and the daemon reads only a name in its own
index, which `_landing_index` in `hosts/components/deploy-ui/files/deploy_ui.py` builds.
The index holds two kinds of file, written in the last 24 hours,
named like a landing log, and regular files rather than symlinks:

- every log in `/tmp/homelab-landings-<user>`, where
  `land.sh --detach` writes when no session dir is set (`land_lib/detach.py`);
- the stdout of each `land` row the in-flight panel listed. A session's landing logs under its
  own `$CLAUDE_JOB_DIR/tmp` or `--log-dir`, which no fixed list of directories covers. A
  foreground landing's stdout is a terminal, which fails the regular-file check.

A landing run as the `claude` user logs under that user's directories, which the daemon
cannot read, so it does not appear. `scripts/deploy_tools/land_lib/outcome.py:HINTS` gives each
verdict a tone and a next step, and the viewer takes them from the cached `land.sh --status`
read (`scripts/deploy_tools/tests/land/test_land_status.py::test_every_verdict_has_a_hint_and_every_next_action_a_label_is_clean`). While
that read fails, every verdict shows as a warning with no next step.

## Game servers

The *Game servers* panel shows each game in `game_servers` (`estate/vars.yml`), which
the component renders into `games.json` beside the daemon (`templates/games.json.j2`) and the unit
names in `DEPLOY_UI_GAMES_FILE`. A game is its server's Deployment plus every Deployment
that runs only while it does, such as its game-stats exporter. `files/deploy_ui_lib/deploy_ui_games.py`
folds them into one state: `running`, `starting`, `stopping`, `stopped`, `partial` (some scaled up,
some down) or `missing`.

- **The state comes from the read-only kubeconfig.** The unit sets `KUBECONFIG` to the operator's
  `~/.kube/config`, the `homelab-readonly` identity, and the panel runs two `kubectl get` calls
  per poll: the Deployments by name, and their pods by `app in (...)`.
- **The console comes from Loki, not from `pods/log`.** `curl` reads the newest 200 lines of
  `{namespace=<ns>,container=<server>}` from the last 7 days through the LAN route in
  `DEPLOY_UI_LOKI`, so a parked server still shows its last run. Loki splits one container
  into a stream per level, and `parse_console` merges them by timestamp.

### Starting and stopping a game

`POST /api/game {game, action}` with `action` one of `start`, `stop` or `restart` scales every
Deployment the game lists, together
(`hosts/components/deploy-ui/tests/test_deploy_ui_game_control.py::test_start_and_stop_scale_every_deployment_of_the_game_is_clean`).
`hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_game_control.py:GameControl`
owns the games' reads and writes, and `App` routes to it as `App.games`. No template renders those counts (ADR-0033), so Flux leaves
them where the panel sets them.

- **Each write is a PATCH to the `scale` subresource, through `curl`.** The token is the
  `games_panel_token` credential, which the unit imports with `ImportCredential=` and
  `/run/credstore` supplies; it travels on curl's stdin as a header file, never in argv, which
  `ps` shows to every user. The API server's URL and CA come from the read-only kubeconfig. Each
  write carries `fieldManager=deploy-ui-games`
  (`hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_game_control.py:GAMES_FIELD_MANAGER`),
  which Flux's takeover leaves alone.
- **A missing credential refuses writes, not the page.** `ImportCredential=` starts the unit
  without it, and each write answers 503 naming the operator's `secret.py set games_panel_token`
  (`hosts/components/deploy-ui/tests/test_deploy_ui_game_control.py::test_a_write_without_the_token_is_unavailable_is_flagged`).
- **A restart is a stop, then a start.** The Deployments are `Recreate` over RWO claims, so
  `finish_restart` waits on its own thread for the game's pods to go, up to `restart_wait_s`,
  then scales back to 1
  (`hosts/components/deploy-ui/tests/test_deploy_ui_game_control.py::test_a_restart_stops_the_game_then_starts_it_again_is_clean`).
  A wait that runs out leaves the game stopped and says so in an audit
  line (`hosts/components/deploy-ui/tests/test_deploy_ui_game_control.py::test_a_restart_whose_pods_never_go_leaves_the_game_stopped_is_flagged`).
- **`start_refused` on a game's entry refuses start and restart**, with its text as the 409
  reason (`hosts/components/deploy-ui/tests/test_deploy_ui_game_control.py::test_a_refused_start_scales_nothing_is_flagged`);
  stop stays allowed (`hosts/components/deploy-ui/tests/test_deploy_ui_game_control.py::test_a_refused_game_can_still_be_stopped_is_clean`).
  The registry is `estate/vars.yml:game_servers`.
- Every action writes one audit line through `audit`, as a cancel does:
  `action=game-<action> game=<name>`, and the restart's outcome as
  `action=game-restart game=<name> result=started|left-stopped`
  (`hosts/components/deploy-ui/tests/test_deploy_ui_game_control.py::test_a_restart_stops_the_game_then_starts_it_again_is_clean`).

## Usage count

The daemon writes one logfmt line per request to its unit journal, under the syslog
tag `deploy-ui` (`SyslogIdentifier=` in
`hosts/components/deploy-ui/templates/deploy-ui.service.j2`):
`request method=GET path=/ status=200 user=<Remote-User>`. The exception is a successful `GET`
on an `/api/` route, which writes no line, because the panels poll those
(`hosts/components/deploy-ui/files/deploy_ui.py:is_poll`,
`hosts/components/deploy-ui/tests/test_deploy_ui_app.py::test_a_panel_poll_writes_no_request_line_is_clean`).
An `/api/` read answered with anything but 200 still writes its line. A panel that cannot read
answers 200 with `unavailable`, so its poll writes none. `user` is the Authelia login
Traefik forwards, and `-` for a caller that reached the port around Authelia. The query
string is dropped, so a log path never reaches the journal
(`hosts/components/deploy-ui/tests/test_deploy_ui_app.py::test_request_line_drops_the_query_and_neuters_a_hostile_user_is_flagged`).

A client that closes the connection mid-response adds a line,
`client-disconnected method=GET path=/ status=200 user=<Remote-User>`, in place of a
`BrokenPipeError` traceback that HostLogErrors would count. It opens with a word
other than `request`, so the count below does not see the request twice
(`hosts/components/deploy-ui/tests/test_deploy_ui_app.py::test_client_closing_mid_response_logs_one_line_no_traceback_is_flagged`).

While a landing runs or waits, the page polls each panel every 10 seconds, an open game
console polls too, and an open landing viewer polls `/api/log` every 2 seconds. With no
landing, all of them ask once a minute, so a landing can show up to a minute late (operator
ruling). An unread queue keeps the faster rate, and a write refreshes at once
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_polling.py::test_an_idle_page_asks_once_a_minute_and_a_busy_one_every_tick_is_clean`).
A request that Authelia answers with a redirect or a 401 reloads the page into the sign-in page
once. An outage does neither, so the page stays
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_polling.py::test_a_signed_out_page_goes_to_sign_in_once_is_clean`).
Those polls show a tab was open, not that anyone used it, so they write no line. Count page
loads and writes:

```bash
journalctl -u deploy-ui --since -30d | grep -cE 'request method=GET path=/ |request method=POST'
```

journald on daniel-box is capped at 1G (`SystemMaxUse`,
`hosts/lib/tests/host_baselines/test_pi_sshd_apt_and_tuning.py::test_journald_and_limits_ship_as_drop_ins`), which held entries back to
2026-07-31 on 2026-09-30, so a 30-day window fits. `hosts/components/deploy-ui/files/deploy_ui.py:request_line`
formats the line with host_lib's `logfmt`, so a path holding a space or a quote is quoted
rather than split
(`hosts/components/deploy-ui/tests/test_deploy_ui_app.py::test_request_line_quotes_a_path_logfmt_would_split_is_flagged`). The component installs `host_lib.py` beside the daemon for it. The `user`
value is narrowed to `[\w.@-]` first, because `logfmt` quotes a newline without escaping it.
The line is unit-tested.

## Libs, the open-PR CI column and verifying a deploy

`host_lib.py` and `ci_verdict.py` are `lib:` entries from `hosts/lib/`, installed beside the
daemon. Keep them here rather than reading the `host-lib` component's copies in
`/usr/lib/homelab/`: only this component's entries can restart the daemon when the module
changes, and daniel-server lists `host-lib` with no deploy-ui. The open-PR table's CI
column is `hosts/lib/ci_verdict.py:checks_verdict` over each PR's status rollup, or `none` for
a PR with no check other than passed commit statuses, such as the one `land.sh` posts before CI starts
(`hosts/components/deploy-ui/tests/test_deploy_ui_reads.py::test_parse_prs_landing_attempt_status_alone_is_no_ci_is_flagged`).
To verify, run
`curl -s http://<daniel-box server_ip>:<deploy_ui_port>/api/inflight` from the box.
