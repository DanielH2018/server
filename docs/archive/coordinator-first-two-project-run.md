# The coordinator tree's first two-project run

Moved from `docs/claude/sessions/issue-claiming-and-fanout.md`, where the rules this run
settled now live under *Decisions, with their dates*.

The tree ran two projects from 2026-11-19 21:26 UTC to 2026-11-20 06:52 UTC. Each
sub-coordinator launched from daniel-box under its own branch, and both projects closed
every issue in their backlogs.

**Validate and CI cleanup** was milestone 22, under `claude/coord-ci-cleanup-2151e1`. Five
batches closed seven issues:

- [#9373] closed [#9251], [#9294] and [#9347], and ended `nothing-to-deploy`.
- [#9391] closed [#9342], and ended `nothing-to-deploy`.
- [#9402] closed [#9246], and ended `nothing-to-deploy`.
- [#9382] closed [#9119], and ended `settled`.
- [#9436] closed [#9145], and ended `nothing-to-deploy`.

The project filed two more issues, [#9314] and [#9224]. A batch of an orchestrator outside the
tree closed both in [#9430], which ended `settled`. That loss is why an open project
reserves its backlog (*Decisions, with their dates*).

**Alert noise** was milestone 21, under `claude/coord-alert-noise-d7b708`. Four batches
closed five issues, and every PR ended `settled`:

- [#9386] closed [#9201] and [#9338]. It changes `k8s/services.yml`, so it landed as a
  serial PR.
- [#9450] closed [#9054].
- [#9461] closed [#9045].
- [#9475] closed [#9118].

The root coordinator recorded that the operator's drill of the `AirflowSchedulerDown` alert
passed. No log read for this section confirms it.

**How the run was read.** Three sources hold what this section states, and each row of the
table names its own.

- The run manifests are in `~/.claude/fanout/retired/` on daniel-box. Each names its
  orchestrator branch, its batches and each batch's host.
- The verdict log is `~/.local/state/homelab/landing-verdicts.jsonl`, one per host.
  On the day of the run, `probe.py landing-verdicts <pr>` read only the log of the host it
  ran on. A batch that
  lands its own draft on daniel-server writes there, so daniel-box's log holds no row for
  [#9450], [#9461] or [#9475].
- The review records are in `~/.local/state/fanout-review/` on the batch's host. Each
  lists the phases the batch ran, under `durations`.

A row marked *recap* comes from the coordinators' recaps, as the root coordinator wrote
them into the plan on 2026-11-20. Nothing on either host was read to confirm it.

| Measure | Result | Read from |
|---|---|---|
| Launches that waited for the launch lock | 1 | recap |
| Launches that timed out on the launch lock | 0 | recap |
| Launches the cross-run file gate refused | 0 | recap |
| Collisions that reached the gate in a form it does not read | 3 | recap; the second is also read from the issue and the PR |
| Batches of the two projects that parked | 0 | review records |
| PRs of other orchestrators that parked behind a serial landing | 2, [#9424] and [#9423] | verdict log, daniel-server |
| Time from a park to a verified re-land | 76 minutes for [#9423], 115 minutes for [#9424] | verdict logs, both hosts |
| Time two serial landings in a row kept other k8s landings out | between 55 and 84 minutes | verdict logs, both hosts |
| Landings of [#9386] before `settled` | 3: `merge-conflict`, `refused`, `pr-ci-red` | verdict logs, both hosts |
| Batches placed on daniel-server | 8 of 9 | manifests |
| Batches of the two projects that ran the conflict resume | 0 | review records |
| Operator steps per project | one approval, plus the drill for Alert noise | recap |

**The launch lock and the serial turnstile held when contended.** One launch waited for
the lock and none timed out. [#9386] landed alone, and [#9418] from another session landed
alone after it.

**The cross-run file gate refused nothing, and three real collisions reached it.** Each
arrived in a form the gate does not read:

- Issue [#9224] named its file by a bare filename. [#9370] made a filename alone in a code
  span count when one tracked file has that name.
- A fix edits files its issue does not cite. Issue [#9054] cites three paths that resolve to
  tracked files. Its fix, [#9450], changed 11 files, and one of the three is among them.
- Master changed a test file under a running batch, and [#9386]'s CI went red on 2026-11-19
  at 23:37 UTC. A landing on master is not a live batch, so the gate compares nothing for
  it.

A clean launch in that run therefore meant that no live batch cited a file the launch
cited. It did not mean that no live batch edited one. The collision the run planned, between [#9118] and
[#9119] in different projects, never reached the gate: [#9382] merged [#9119]'s fix on
2026-11-19 at 23:15 UTC, and [#9118] launched on 2026-11-20 at 04:41 UTC.
[#9479](https://github.com/DanielH2018/server/issues/9479) proposed comparing the files a
live batch has edited, and the gate reads them from each live batch's open PR (*One launch
at a time, and files held across runs*).

**The serial rule's cost was two landings in a row.** [#9386] and [#9418] both change
`k8s/services.yml`. `docs/deploy/landing/landing.md`, *Rules that refuse a merge*, holds the timings.

**The conflict resume ran once, outside the two projects.**
[#9421](https://github.com/DanielH2018/server/pull/9421) merged on 2026-11-19 at 23:50
UTC. The batch for [#9377], launched by `worktree-simplification-audit-wave3` on 2026-11-20
at 02:02 UTC, ran the `conflict` and `review-conflict` phases, and its PR [#9454] ended
`settled`. No batch of the two projects ran either phase. [#9436] ended `merge-conflict`
twice after #9421 merged, and both landings ran on daniel-box, outside the batch's unit,
where the resume does not apply.

**Three paths were not exercised:**

- A stop-and-resume of a sub-coordinator. Neither sub-coordinator restarted.
- A gate refusal between two projects.
- A park caused by `DEPLOY_HOLD`. No promotion failed, so both parks were refusals behind
  a serial landing.

**Five planned measures were not read.** The plan asked how long a landing waits for the
landing turn, how often a serial PR reaches `queue_machine.DRAIN_S`, how long a unit's land phase
runs, each session's GitHub quota, and whether the root's view goes stale. The run
recorded none of them.

The run changed the tooling six times, and each change edited the section it touched:
*One landing of a PR at a time* in `docs/deploy/landing/landing.md`, the bare-filename rule and
*A batch whose landing conflicts with master* on this page, the lander rulings under
*A parked batch*, *An open project reserves its backlog*, and the last two entries of
*Decisions, with their dates*. It also filed six findings:
[#9367](https://github.com/DanielH2018/server/issues/9367),
[#9384](https://github.com/DanielH2018/server/issues/9384),
[#9400](https://github.com/DanielH2018/server/issues/9400),
[#9401](https://github.com/DanielH2018/server/issues/9401),
[#9431](https://github.com/DanielH2018/server/issues/9431) and
[#9434](https://github.com/DanielH2018/server/issues/9434).

[#9045]: https://github.com/DanielH2018/server/issues/9045
[#9054]: https://github.com/DanielH2018/server/issues/9054
[#9118]: https://github.com/DanielH2018/server/issues/9118
[#9119]: https://github.com/DanielH2018/server/issues/9119
[#9145]: https://github.com/DanielH2018/server/issues/9145
[#9201]: https://github.com/DanielH2018/server/issues/9201
[#9224]: https://github.com/DanielH2018/server/issues/9224
[#9246]: https://github.com/DanielH2018/server/issues/9246
[#9251]: https://github.com/DanielH2018/server/issues/9251
[#9294]: https://github.com/DanielH2018/server/issues/9294
[#9314]: https://github.com/DanielH2018/server/issues/9314
[#9338]: https://github.com/DanielH2018/server/issues/9338
[#9342]: https://github.com/DanielH2018/server/issues/9342
[#9347]: https://github.com/DanielH2018/server/issues/9347
[#9370]: https://github.com/DanielH2018/server/pull/9370
[#9373]: https://github.com/DanielH2018/server/pull/9373
[#9377]: https://github.com/DanielH2018/server/issues/9377
[#9382]: https://github.com/DanielH2018/server/pull/9382
[#9386]: https://github.com/DanielH2018/server/pull/9386
[#9391]: https://github.com/DanielH2018/server/pull/9391
[#9402]: https://github.com/DanielH2018/server/pull/9402
[#9418]: https://github.com/DanielH2018/server/pull/9418
[#9423]: https://github.com/DanielH2018/server/pull/9423
[#9424]: https://github.com/DanielH2018/server/pull/9424
[#9430]: https://github.com/DanielH2018/server/pull/9430
[#9436]: https://github.com/DanielH2018/server/pull/9436
[#9450]: https://github.com/DanielH2018/server/pull/9450
[#9454]: https://github.com/DanielH2018/server/pull/9454
[#9461]: https://github.com/DanielH2018/server/pull/9461
[#9475]: https://github.com/DanielH2018/server/pull/9475

[#9045]: https://github.com/DanielH2018/server/issues/9045
[#9054]: https://github.com/DanielH2018/server/issues/9054
[#9118]: https://github.com/DanielH2018/server/issues/9118
[#9119]: https://github.com/DanielH2018/server/issues/9119
[#9145]: https://github.com/DanielH2018/server/issues/9145
[#9201]: https://github.com/DanielH2018/server/issues/9201
[#9224]: https://github.com/DanielH2018/server/issues/9224
[#9246]: https://github.com/DanielH2018/server/issues/9246
[#9251]: https://github.com/DanielH2018/server/issues/9251
[#9294]: https://github.com/DanielH2018/server/issues/9294
[#9314]: https://github.com/DanielH2018/server/issues/9314
[#9338]: https://github.com/DanielH2018/server/issues/9338
[#9342]: https://github.com/DanielH2018/server/issues/9342
[#9347]: https://github.com/DanielH2018/server/issues/9347
[#9370]: https://github.com/DanielH2018/server/pull/9370
[#9373]: https://github.com/DanielH2018/server/pull/9373
[#9377]: https://github.com/DanielH2018/server/issues/9377
[#9382]: https://github.com/DanielH2018/server/pull/9382
[#9386]: https://github.com/DanielH2018/server/pull/9386
[#9391]: https://github.com/DanielH2018/server/pull/9391
[#9402]: https://github.com/DanielH2018/server/pull/9402
[#9418]: https://github.com/DanielH2018/server/pull/9418
[#9423]: https://github.com/DanielH2018/server/pull/9423
[#9424]: https://github.com/DanielH2018/server/pull/9424
[#9430]: https://github.com/DanielH2018/server/pull/9430
[#9436]: https://github.com/DanielH2018/server/pull/9436
[#9450]: https://github.com/DanielH2018/server/pull/9450
[#9454]: https://github.com/DanielH2018/server/pull/9454
[#9461]: https://github.com/DanielH2018/server/pull/9461
[#9475]: https://github.com/DanielH2018/server/pull/9475
