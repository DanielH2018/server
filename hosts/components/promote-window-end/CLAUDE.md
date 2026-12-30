# `hosts/components/promote-window-end`

## Autonomous-role contract (the timer dispatches a promote run with no human in the loop)

- **Scope / exclusions:** one `workflow_dispatch` of `.github/workflows/promote.yml` on master
  a week, for master's newest green commit. It reads one page of CI runs and changes no
  repository setting, tag, variable or file. `promote.py decide` still owns whether anything
  moves, and refuses a commit without green CI.
- **Mode (explicit and reversible):** the timer's enable link in daniel-box's package arms it.
  Reverting this component stops it on the install that drops it, and
  `sudo systemctl stop homelab-promote-window-end.timer` (**operator-only**) stops it until the next install.
  With the timer stopped, the commits merged in the window wait for the next merge, and
  `PromotionStalled` pages after two hours.
- **Authoritative sources:** CI's newest successful push run on master, as
  `actions/workflows/ci.yml/runs` returns it, and the window keys in `estate/vars.yml`, which
  render the timer's minute. `scripts/deploy_tools/promotion_window.py:end_cron` derives the
  same minute for the test.
- **Abort valves:** a CI run list that does not name a 40-hex commit dispatches nothing.
  `Persistent=false` keeps a daniel-box that was down at the minute from dispatching at boot.
  A failed read or dispatch runs once more after a minute (`Restart=` with `RestartMode=direct`).
  After that the next merge is the fallback.
- **Required evidence, every run:** one `status=up dispatched promote for <sha>` line, or a
  `status=down` line naming the read or dispatch that failed, in `journalctl -t
  promote-window-end`, and the dispatched run in `ghread run list --workflow promote.yml`.
- **Next-run review:** a page names homelab-promote-window-end.service. Read
  `journalctl -t promote-window-end`. A refused dispatch means `sys_user`'s gh login is not
  DanielH2018 or has lost the `workflow` scope; anything else is gh or GitHub. Until a merge or
  a dispatch by hand, the window's commits are not deployed.

ENFORCED: hosts/lib/tests/components/test_promote_window_end_component.py, which renders the
package and holds the timer to the window's end,
hosts/lib/tests/components/test_backprop_component.py, which holds its enable link and page, and
hosts/tests/repo_crons/test_promote_window_end_dispatch.py, which runs the rendered script
against a stubbed gh.
