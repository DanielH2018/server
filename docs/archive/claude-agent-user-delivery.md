# The `claude` agent user: delivery history

The `claude` agent user shipped in slices, from the design the operator approved on
2026-10-04. [Claude as its own UNIX user](../claude/sessions/claude-agent-user.md) holds the
rules that run, arranged by topic. Its *Status* table maps each slice number to the section
that holds that slice's rules. This page keeps what only describes the delivery: an account
that was replaced, a plan that was dropped, and a page that was removed.

## The delivery order

| Slice | What it delivered |
|---|---|
| 1 | A read-only `claude` user an operator can open a session as |
| 2 | Claude opens PRs under its own GitHub identity |
| 3 | Merged agent work lands and deploys through a lander unit |
| 4 | The phone host `claude-rc.service` runs as `claude` |
| 5 | The homelab-ui login, the agent's browser, and a fan-out agent on daniel-server |
| 6 | Retire Claude sessions as `ubuntu` |
| 7 | A pre-merge dry run without secrets, never built; [#11280](https://github.com/DanielH2018/server/issues/11280) holds the plan |

## The account the agent replaced

**HISTORY —** `claudemachineacct1` replaced `DanielClaudeBot` on 2026-11-13 (#5126). GitHub
has hidden `DanielClaudeBot` since 2026-10-10. Everything it authored returns 404 to every
other account: its pull requests and its issues. 70 numbers from #3622 to #4247 are hidden,
so `findings.py` cannot list or search them, or match a new finding against them. #8216
re-filed the 2026-10-10 review's findings under the operator's account, and #8328 lists the
rest. Both hosts kept their signing keys: the operator moved each public half from the old
account to the new one as a Signing Key.

## Peer users were dropped

**HISTORY —** The first slice 5 design was a no-sudo `claude` user on daniel-server and
daniel-pi for `probe.py`'s ssh paths. `probe.py` has one ssh path, a Docker inspection on the
Pi. That path needs the `docker` group, which is root-equivalent, and it returns every
container's environment, secrets included. A no-sudo peer user would add an ssh login on two
hosts and unlock nothing, so the operator dropped it. The Pi container checks stay
operator-run. Peer users return only with a concrete need, such as a read-only container
listing that strips the environment.

A full agent user on daniel-server came later, for fan-out alone. It has a clone, `uv`,
Claude Code, a GitHub identity and a signing key, which a batch needs and a bare ssh login
would not give.

## The uid metric paged until 2026-10-17

**HISTORY —** `claude_uid_processes{uid}` counts processes named `claude` by their real uid.
An alert on a watched uid paged until 2026-10-17 (#5125). Background jobs and fan-out still
start as `ubuntu`, so the page held monitor-bridge's Memory tile DOWN for days and hid real
memory pages. The series stays, and no alert rule reads it.
