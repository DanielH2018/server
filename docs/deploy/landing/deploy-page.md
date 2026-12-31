# The Deploy Page

The Deploy page shows the landing queue, the open changes, the landing logs and the game
servers. It is at `deploy.<domain>` and at `deploy.local.<domain>`, behind Authelia two-factor.
It starts no landing and no deploy: `land.sh` does, from a terminal or a session.

## In flight

The process table is folded under *Locks and processes*, because the *Landing queue* repeats it.
It opens by itself for something the queue lacks, such as a held lock or a process that is no
landing.

## Landing queue

Each landing in flight shows its place, its state and the time in that state. Gauges above show
the landing turn, the landing slots, the deploy hold and master CI. A row has a `log` button,
and a landing on daniel-box has a `cancel` button. `cancel` asks first, then stops the landing.
*Recently finished landings* sits below, starts folded and shows the newest five.

The page reads once a minute when nothing runs, so a landing can show up to a minute late.

## Changes

The table has one row for each open change: its pull request, or its fan-out batch before the
pull request exists. A row names its stage, its state, the time in that state and what it waits
on. The stage, host and text filters narrow the rows. A finished row is hidden until you press
`show`.

### Needs attention

The block under the title lists the changes that stand still until somebody acts.

| What the row says | Does it clear by itself? | What you do |
|---|---|---|
| CI failed on an open pull request | No | Have a session fix it, or close the pull request. |
| A landing died, or was stopped, after its merge | No | Run `land.sh` for it again. A landing stopped before the merge needs nothing. |
| Master CI was red after the merge | Yes, after a later green deploy, unless this pull request turned master red | For the exception, fix master in a new pull request. |
| A deploy was held or timed out | Yes, once a later deploy includes it | Nothing, unless a deploy hold still stands. |
| The check after a deploy failed | Yes, once a later deploy passes and no deploy hold is set | Find the service that failed it. |
| A service came up unhealthy | Yes, once a later landing of that service is healthy | Look at the service. |
| A host has not installed its package | No | Once the host has installed it, run `land.sh` again. |
| Apply by hand | No | Do the step, then press `dismiss`. |
| A batch is held back for memory | Yes, when it uses less | Wait. |

Closing a pull request without merging it clears its row. `dismiss` states that you did the step
by hand. The row stays in *Changes*, and `restore` flags it again. A yellow note names a source
the page cannot read. It means that the state is unknown, not that nothing needs you.

## Landing logs

The `log` button shows one landing's log, split into its steps. `[` and `]` move between the
landings in flight. The page lists logs from the last 24 hours. A landing that runs as the
`claude` user does not appear.

## Game servers

Each game shows its state and the last lines of its console, a stopped game's last run included.

### Starting and stopping a game

Press `start`, `restart` or `stop` on the game. The page asks first. A restart stops the game,
waits for it to end and starts it again. When it does not end in time, the game stays stopped.
A `start` or `stop` pressed during the wait ends the restart.
A game that refuses to start shows the reason. When the page answers that a credential is
missing, run the command the answer names.

## Usage count

This command counts page loads and button presses over 30 days, on daniel-box:

```bash
journalctl -u deploy-ui --since -30d | grep -cE 'request method=GET path=/ |request method=POST'
```

`hosts/components/deploy-ui/CLAUDE.md` holds who may reach the page, and the rules for changing
it.
