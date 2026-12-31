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
(`docs/deploy/landing/deploy-page.md`, *Needs attention*). Every write passes the same guard,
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
`no answer: <error>` in the same red
(`hosts/components/deploy-ui/tests/test_deploy_ui_page_polling.py::test_a_signed_out_write_never_reads_as_done_is_flagged`).
The message does not say the action failed, because the
daemon may have carried it out before the connection dropped. The page then refreshes, and
does not send the write again.

The page has no `land` button, by operator ruling; `docs/archive/landing-architecture-plan.md` has the history.

## Seeing a page change before a merge

To see this checkout's page with live data, run `uv run python scripts/dev/deploy_ui_preview.py`
and open the address it prints. Check it at a phone width too. The preview reads the page file on
each request, passes each read to the running daemon and refuses every write
(`scripts/dev/tests/repo_tools/test_deploy_ui_preview.py::test_a_write_is_refused_and_never_reaches_the_daemon`).
It does not run the checkout's daemon, so a change to the daemon's Python does not show in it.

## Rules for editing the daemon and the page

Each panel's rules are its tests, under `hosts/components/deploy-ui/tests/` and
`scripts/deploy_tools/tests/land/`. Read a panel's tests before you change it. The headings
named in italics here are the panels, as `docs/deploy/landing/deploy-page.md` describes them for
the operator.

What the page may read and do:

- A panel reads the daemon's cached reads and adds no poll and no GitHub call (*Landing queue*, *Changes*).
- Only a `land` row is cancellable, and the daemon removes no landing record (*In flight*, *Landing queue*).
- The page keeps no list of stages or states, and the daemon copies no verdict, cause or `next`
  token. Each reads what `land.sh --status` and `fanout.py board` send. The page's `word`
  holds abbreviations only, never state names (*Landing queue*, *Changes*).
- `fuser` lists a process that waits for a lock exactly like the one that holds it, so a waiter
  comes from `/proc/locks`. The pid on a granted line there can be dead, so the holder comes from
  `fuser` (*In flight*,
  `hosts/components/deploy-ui/tests/test_deploy_ui_app.py::test_inflight_lists_the_tree_lock_holder_and_waiter_is_clean`).
- The page names a log by file name and the daemon reads only a name in its own index, never a
  path (*Landing logs*).

What a failed or late read may say:

- A source that is unread, lagging or partial is named on the page. It never reads as all clear or
  as an empty queue (*Needs attention*,
  `hosts/components/deploy-ui/tests/test_deploy_ui_page_js.py::test_an_unread_source_is_named_and_never_reads_as_all_clear_is_flagged`).
- A read that exits with a usage line is a lagging checkout, not a failure; the shared mapping
  `hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_reads.py:UsageErrors` owns it (*Landing queue*).
- A key added to the status read is absent until `homelab-checkout-sync` pulls the code that
  prints it. While absent it reads as the value that keeps every flag on (*Landing queue*).

What clears a flag (*Needs attention*):

- `prod` holding the merge commit clears only a landing whose one open action was the promotion of
  a green commit. It never clears a failed soak, because `prod` holds that commit from the moment
  the soak fails
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes_properties.py::test_a_failed_soak_clears_only_once_last_good_passes_its_merge_with_no_hold`),
  and never an `unhealthy` landing
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_merged_pr_that_came_up_unhealthy_keeps_its_flag_though_prod_holds_it_is_flagged`).
- A `ci-red` landing clears only once `prod` holds a green commit pushed after its merge,
  because its own merge commit never went green
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_merged_ci_red_pr_clears_once_prod_holds_a_green_commit_pushed_after_its_merge_is_clean`).
- An `unhealthy` landing clears only when a later landing that gated each tag it found
  unhealthy ends with the verdict the read's `regraded_by` names. A record with no tags is never
  regraded
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_an_unhealthy_pr_clears_once_a_later_landing_settles_the_tag_that_failed_is_clean`).
- Compare `prod` with the landing's own times, never with zero lag. `prod` trails master after every
  merge, so a rule that waits for no lag flags every older row again at each merge
  (`hosts/components/deploy-ui/tests/test_deploy_ui_changes.py::test_a_closed_pr_and_a_merged_one_prod_holds_need_nothing_is_clean`).
- A dismissal is keyed to one landing, never to its PR, so a later landing shows its flag
  (`hosts/components/deploy-ui/tests/test_deploy_ui_dismissals.py::test_a_later_landing_of_the_same_pr_shows_its_flag_again_is_flagged`).
  A failed or partial read drops no dismissal, and an unreadable store keeps every flag.

The page's layout (*Landing queue*):

- A section added to the page sits inside a `section.panel`, or it draws unstyled.
- A phone has no hover and hides the table's header. Write a tooltip's text where a phone shows it,
  and give a cell its header's words in `data-l`.
- `test_deploy_ui_page_js.py` skips where node is absent. Read a skip as untested. No test lays the
  page out, so look at a layout change at a phone width.

Game servers and the request log:

- The games token travels on curl's stdin, never in argv, which `ps` shows to every user. No
  template renders a game's replica count, so Flux leaves it alone (*Starting and stopping a game*).
- A game's restart waits for its pods to go before it scales up, because its claims are RWO
  (*Starting and stopping a game*).
- A panel's poll writes no request line, and a disconnect line opens with a word other than
  `request`, or the usage count is wrong (*Usage count*).

## Libs, the open-PR CI column and verifying a deploy

`host_lib.py` and `ci_verdict.py` are `lib:` entries from `hosts/lib/`, installed beside the
daemon. Keep them here rather than reading the `host-lib` component's copies in
`/usr/lib/homelab/`: only this component's entries can restart the daemon when the module
changes, and daniel-server lists `host-lib` with no deploy-ui. The open-PR table's CI
column is `hosts/lib/ci_verdict.py:checks_verdict` over each PR's status rollup, or `none` for
a PR with no check other than passed commit statuses, such as the one `land.sh` posts before CI starts
(`hosts/lib/tests/host_lib/test_ci_verdict_properties.py::test_a_passed_commit_status_never_moves_the_checks_verdict`).
To verify, run
`curl -s http://<daniel-box server_ip>:<deploy_ui_port>/api/inflight` from the box.
