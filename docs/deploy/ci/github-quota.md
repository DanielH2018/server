# GitHub API Quota

GitHub meters API calls per identity, per hour. Every Claude session on a host that uses one
identity spends one quota, so one session's burst of calls can refuse every other session, the
lander and the operator's own terminal. A ledger on each host records which session made which
call, and `gh-quota status` shows it. The ledger records and refuses nothing. The decision is
[A GitHub API Budget per Session](../../adr/0034-github-quota-is-budgeted-per-session-in-the-wrappers.md).

| Part | State |
|---|---|
| A ledger that `ghread`, `scripts/lib/gh.py` and the host REST readers record each call in, and `gh-quota status` | Runs on daniel-box and daniel-server |
| A session ceiling, a reserve and a write pace, enforced inside those wrappers | Not built |
| Conditional REST reads (`If-None-Match`) in `github_rest.github_get` | Not built |
| Identical reads from many sessions costing one GitHub call | Ruled out on 2026-11-26 ([below](#issue-and-board-state-is-read-live)) |

## Reading the ledger

```text
$ gh-quota status
tok-2edb9dd14a9a graphql: 3120/5000 used, resets 15:20 UTC; 2 sessions made 1012 calls; 2108 beyond the ledger (68%); 1 at or over 20%; --all lists 1 more
  7c1e90aa-0000-4000-8000-000000000001  1000 calls  issue list x960, pr view x40
tok-2edb9dd14a9a writes: 12/80 in the last minute, 140/500 in the last hour
```

Each open quota window gets one count line per bucket, naming every identity that shares it.
Under it come only the sessions at or above `ATTENTION_SHARE` of the bucket's limit. Each
identity that wrote in the last hour then gets one writes line.

| Command | What it does |
|---|---|
| `gh-quota status` | A count line per shared window and bucket, then only the sessions over the share. |
| `gh-quota status --all` | Every session, with its calls by class. |
| `gh-quota status --json` | The same windows as one line of compact JSON. Each row also carries `writes_minute` and `writes_hour`, summed over its identities. |
| `gh-quota mode` | Prints the mode. The mode changes through `gh_quota_mode` and the next package version. |

`gh-quota` is a reporting tool. It runs no `gh` call for a caller, so it is not a second shim.

- **The ledger counts calls, not points.** The module does not see the HTTP requests `gh` makes,
  and one GraphQL call can cost several points. `status` therefore prints the recorded calls
  beside what GitHub counted, and does not scale one to fit the other.
- **"Beyond the ledger" is what GitHub counted above the recorded calls.** For `core` it is what
  reached GitHub around the recording paths: a session's writes, the operator's terminal and the
  operator's PC. For `graphql` it also holds the points a recorded call cost above one. The other
  host's calls count too: daniel-box and daniel-server spend one quota through two tokens, and
  each host keeps its own ledger file. A figure for both hosts needs both hosts' `truth` and
  `spend` tables joined on GitHub's reset epoch.
- **A secondary limit can arrive in the primary quota's words.** GitHub publishes no count for
  the secondary limits, so the count lines can read healthy while GitHub refuses writes.
  `scripts/lib/gh_rate_limit.py:remedy` reads the named quota's headroom to tell the two apart. A
  refusal with calls left is the secondary limit, and the landing says to wait and re-run instead
  of repeating the refused call.

### The writes line

The writes line is the ledger's own count against the content-creating limits. `record` stamps
each write with its time, and `status` counts an identity's writes in the last minute and the last
hour against 80 and 500 (`WRITES_PER_MINUTE`, `WRITES_PER_HOUR`). A write is a `gh api` call that
sends a body or a non-GET method, a GraphQL mutation, or a porcelain subcommand in
`_WRITE_SUBCOMMANDS`, such as `pr create` or `pr ready`
(`hosts/components/gh-quota/files/gh_quota.py:is_write`). The count can err in both directions. A
bare `gh` in a session's shell never reaches the ledger, so its writes are missing. `record` runs
before the call, so a write GitHub refused is still counted.

## Whose quota a caller spends

| Class of caller | Identity |
|---|---|
| The operator's terminal and PC | `DanielH2018` |
| The lander, which merges and deploys as the operator (`claude-land@.service`) | `DanielH2018` |
| A session that starts as `ubuntu`, which reads `~ubuntu/.config/gh/hosts.yml` | `DanielH2018` |
| A session that starts as `claude` | `claudemachineacct1` |

GitHub enforces this partition, so it needs no code here.
[Sessions that start as `claude`](../../claude/sessions/claude-agent-user.md#sessions-that-start-as-claude)
says which sessions start as which user.

## GitHub's rules the design rests on

| Rule | Source |
|---|---|
| All of one user's tokens share one quota: personal access tokens, OAuth tokens and GitHub App user tokens. | [REST rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api) |
| REST and GraphQL are separate quotas: 5,000 requests and 5,000 points per hour for a user. | [GraphQL rate limits](https://docs.github.com/en/graphql/overview/rate-limits-and-query-limits-for-the-graphql-api) |
| A GraphQL query costs its connection count divided by 100, with a minimum of 1 point. A query can ask for its own `rateLimit { cost }`. | [GraphQL rate limits](https://docs.github.com/en/graphql/overview/rate-limits-and-query-limits-for-the-graphql-api) |
| `GET /rate_limit` does not count against the primary quota. | [REST rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api) |
| A REST conditional request that returns `304 Not Modified` does not count, when it carries an `Authorization` header. The pages state no GraphQL equivalent. | [REST best practices](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api) |
| Secondary limits also apply: 100 concurrent requests, 900 REST points per minute, 2,000 GraphQL points per minute, 80 content-creating requests per minute and 500 per hour. | [REST rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api) |
| "You may not share API tokens to exceed GitHub's rate limitations." | [Terms of Service, section H](https://docs.github.com/en/site-policy/github-terms/github-terms-of-service#h-api-terms) |

`gh pr` and `gh issue` read through GraphQL. `gh api` and
`hosts/lib/github_rest.py:github_get` read through REST.

## The design

### The wrappers that already stand in front of GitHub

Three paths reach GitHub from a host, and each has one owner.

| Path | Owner | Who uses it |
|---|---|---|
| A read from a session's shell | `ghread`, the one GitHub shim, shipped by the dotfiles repo | every session, with no permission prompt |
| A `gh` call from a repo Python tool | `scripts/lib/gh.py` | `findings.py`, fan-out, `land_lib`, the probes. The `git-and-gh-go-through-lib` census row in `tests/repo/census_rows/test_census_rows_python.py` refuses a bare `["gh", …]` elsewhere. |
| A REST read with no `gh` | `hosts/lib/github_rest.py:github_get` | `await_ci.py`, checkout-sync, the builder, `renovate_dashboard.py`. `forge.py`'s `GitHub` client sends through its own transport and records through `github_rest.count_github_call`. |

**The design adds no shim.** GitHub gets one shim, `ghread`, by the operator's ruling of
2026-11-14. The budget is a library that those three owners call.

**claude-guard sends a session's bare read to `ghread`.** Its `ghread-route` rule denies the bare
read and names `ghread` in the denial, and `gh run watch` is pointed at `cc-wait gh-ci`. A
session's write stays bare, because `ghread` refuses every write by construction, which is what
makes its blanket allow rule safe. The ledger therefore never sees a bare write, and a session
that loops on one can still trip GitHub's burst limit. A repo tool's write goes through
`lib/gh.py` and is recorded.

### A ledger the three owners call

```text
session shell read ── ghread ──────────────┐
repo Python tool ──── lib/gh.py ───────────┼── gh_quota: record
host REST reader ─ github_rest.github_get ─┘       │
                                                   └── ledger under /var/lib/gh-quota/

bare gh (a session's write, the operator's terminal)
        └── not recorded; GitHub still counts it, and it prints as `beyond the ledger`
```

`gh_quota` is one Python module. A wrapper calls `record(args)` before it runs `gh`. `record`
takes the arguments the wrapper is about to hand `gh`, names the call's bucket and class, adds one
to the session's count, and stores `GET /rate_limit` beside the counts when `SAMPLE_EVERY_S` has
passed.

**One home, three importers.** The `gh-quota` host component ships the module as
`/usr/lib/homelab/gh_quota.py`, because a host timer imports only root-owned code.
`scripts/lib/gh.py` imports the repo's copy of the same file through a path insert, and `ghread`
imports the packaged path when it exists. On a host without the package, such as the operator's
PC, `ghread` records nothing. A session runs the `scripts/lib/gh.py` of its own branch.

**The ledger** is one SQLite file per quota identity under `/var/lib/gh-quota/`. The directory is
on disk because a spike is investigated after the hour it happened in, and both hosts reboot every
Sunday. The ledger keeps each window for 8 days. A ledger drops its old windows only when it is
written again, so `systemd-tmpfiles-clean` removes a file that nothing has written for those 8
days. The age counts only the modification time, because `gh-quota status` opens every file and so
refreshes its access time (`hosts/components/gh-quota/tmpfiles.d/homelab-gh-quota.conf`).

**The identity** is a fingerprint of the token `gh` uses for the call: `GH_TOKEN` or
`GITHUB_TOKEN` when the caller sets one, and otherwise what `gh auth token` prints in the caller's
environment. The module asks `gh` instead of repeating the rule, at about 30 ms per counted call
and no GitHub call. The uid alone is not an identity, because one uid can use more than one token.
A caller whose `gh` has no token gets the uid as its identity. Two tokens of one GitHub user spend
one quota and get two ledger files.

**A counted call writes the ledger in one transaction.** `record` claims a due sample in one short
write, runs `gh api rate_limit` while holding no lock, and then writes the sample's rows, the prune
and the call's own row under one `BEGIN IMMEDIATE`. A writer waits up to `LOCK_WAIT_S` (5 seconds)
for another writer, and then the call goes ahead unrecorded with a `database is locked` line in
`failures.<uid>`. The ledger stays in SQLite's rollback journal, not WAL: WAL's `-wal` and `-shm`
files take the writer's `umask`, and a reader running as another uid could then not open the
ledger.

**The session key** is the first of these that exists:

1. `CLAUDE_CODE_SESSION_ID`, which Claude Code exports to every Bash call. `ghread` passes it
   through. A subagent shares its parent's value, so its spend counts as the session's.
2. The systemd unit name from `/proc/self/cgroup`, for a timer or the lander.
3. `operator`, for a call with neither. It covers every process outside a Claude session and
   outside a `.service` unit, such as an ssh login or a tmux scope.

**Classification** is `classify` in the module: a `gh` argv to a bucket and a call class, such as
`graphql` and `pr list`. `gh auth`, `gh config`, `gh version` and `gh api rate_limit` are free and
write no row. A `gh api` write records as `api mutation` or `api write`, apart from a read.

**Each sample names its caller.** The ledger's `sampler` table, keyed by window and bucket like
`truth`, stores three facts about the last caller that sampled that window: its session key, the
resolved path of its `gh`, and the names of its `GH_*` and `GITHUB_*` variables. It never stores
their values. Each line of a `failures.<uid>` file carries the failing caller's session key after
its timestamp. The `sampler_process` table, keyed the same way, stores the sampling process's full
`/proc/self/cgroup` line and the `comm` names of the process and its ancestors, joined by `<`,
such as `python3<bash<tmux: server`. It stores `comm` only, never a command line, because an argv
can carry a token. To name a window's caller, read both tables beside `truth`. daniel-box has no
`sqlite3` binary, so read them with Python:

```bash
uv run python3 -c "import sqlite3; db = sqlite3.connect('file:/var/lib/gh-quota/tok-<fingerprint>@1000.sqlite?mode=ro', uri=True); [print(r) for r in db.execute('SELECT t.window, t.bucket, t.used, s.session, s.gh, s.env_names, p.cgroup, p.ancestry FROM truth t JOIN sampler s USING (window, bucket) LEFT JOIN sampler_process p USING (window, bucket) ORDER BY t.window')]"
```

**GitHub answers one token from two counters per bucket.** GitHub chooses which counter answers,
so neither the caller nor the token separates them. Both `graphql` and `core` do this, and
GitHub's reported reset for one `core` window moves by up to 45 seconds between samples. The
ledger handles both in two ways, and neither tells the two counters apart:

- A sample whose reset is within `RESET_DRIFT_S` (120 seconds) of a stored window updates that
  window. Any reset further away is a window of its own.
- `status` and a new call's window both follow the freshest sample, ordered by `sampled`, not the
  live window that ends last. A stale sample of the other counter can outlive a fresh one by many
  minutes.

**The mode** is `off` or `record`. The component's `gh_quota_mode` default renders it into
`/etc/gh-quota.conf`, and a host's vars can override it. In `off`, `record` returns at once.
`GH_QUOTA_MODE=off` in one call's environment is `off` for that call. Without one, a call whose
environment holds `PYTEST_VERSION` is `off`, so a test's fake `gh` call never lands in the host's
ledger. pytest exports that variable itself, so `-o addopts=""` cannot drop it the way it drops a
plugin
(`hosts/components/gh-quota/tests/test_gh_quota.py::test_a_call_under_pytest_records_nothing_where_the_host_records`).
The `leakguard` plugin also sets `GH_QUOTA_MODE=off` for the whole suite, because `github_rest`
loads the host's installed module, which can be older than the checkout.

**The module fails open.** A ledger it cannot open, lock or parse lets the call through and counts
the failure in a second file that `gh-quota status` reads. `status` counts the failures of the
same 8 days the ledger keeps, and a failure file at its size limit drops the older lines. For the
same reason `scripts/lib/gh.py` imports the module optionally: a copy of the tree without it runs
`gh` uncounted. A fan-out batch from another repo runs `findings.py` from a snapshot of this tree,
and `SNAPSHOT_PATHS` carries the module so those calls are counted.

### REST readers that do not run `gh`

`github_rest.github_get` records each authenticated read as `api rest <path template>`, such as
`api rest repos/{o}/{r}/actions/runs`, under the token the read sends and against the caller's
session key. A systemd timer such as the builder or checkout-sync therefore shows under its own
service name, and the builder's token gets a ledger file of its own. `gh-quota status --all` also
totals each `api rest` template across the sessions of a window, below the session lines.

`status` joins the identities whose windows in a bucket share GitHub's limit and a reset within
`RESET_DRIFT_S`, because every token one user owns spends that user's one quota. It prints one
count line per joined window, named by its identities joined with `+`, and that line's spend
beyond the ledger subtracts the recorded calls of every identity in it. A window joins only while
its sample reads the same counter as the others: one user's count only rises within a window, so a
later sample that counts less than an earlier one belongs to another user. Two different users
whose windows reset within `RESET_DRIFT_S` and whose samples happen to rise with time are still
joined, because no sample names a token's owner.

An anonymous read spends the source IP's limit, so it is not recorded. `github_rest` loads the
module from `/usr/lib/homelab/gh_quota.py` by path, because a component's copy sits beside its own
script, where a bare import cannot find the module. A host without the gh-quota component records
nothing. `homelab-builder.service` and `homelab-renovate-dashboard.service` list
`/var/lib/gh-quota` in their `ReadWritePaths=`, because their sandboxes would otherwise refuse the
write
(`hosts/lib/tests/host_lib/test_github_rest.py::test_every_sandboxed_unit_that_reads_through_github_rest_can_write_the_ledger`).

### What no ledger records

These callers spend the operator's `core` quota beyond both hosts' ledgers:

| Caller | Calls | Why no ledger records it |
|---|---|---|
| monitor-bridge's deploy-pipeline exporter | Only the reads whose answer changed. It sends two GETs per 300 s cycle, plus a compare when a green run postdates `prod`'s or `prod`'s run is off the page, each with its URL's last `ETag`, and GitHub does not count the 304 an unchanged read gets (`k8s/roles/monitor-bridge/files/bridge/net.py:_get_json_conditional`) | It runs in the cluster, where no host ledger file is reachable |
| `promote` | a few per master push, through `PROMOTE_TOKEN` | It runs on a GitHub Actions runner, which has no gh-quota module |
| airflow's `github_daily_rollup` | a few pages of 100 workflow runs, once a day at 02:00 UTC | It runs in the cluster |
| `github-ruleset-drift` and `github-interaction-limit` | about 10 a day | They call `curl` from bash, not `github_rest` |
| a session's bare `gh` write, and the operator's terminal and PC | unmeasured | `ghread` refuses writes, and the operator's calls go around every wrapper |

With the exporter's conditional reads, a quiet hour leaves nothing beyond the two hosts' ledgers
(measured 2026-11-23 to 2026-11-26). Busy hours still leave calls that rise with session activity,
about 31% over that period. By elimination those are bare `gh` writes and the operator's own
calls.

## Not built: enforcement

The decision includes three rules that an `admit` step would apply before a call. No code applies
them, so no wrapper holds or refuses a call for the ledger.

| Rule | Condition | Who it stops |
|---|---|---|
| Session ceiling | The session's spend in the window has reached its ceiling for that bucket | That session only |
| Reserve | GitHub's `remaining` for the bucket is at or below the reserve | Every caller except the lander and the operator |
| Write pace | The identity's last write through a wrapper was less than one second ago | That write, until its turn |

The design defends against a runaway loop, not against a session that evades the ledger on
purpose.

## What the design leaves out

- **No `gh` shim on `PATH`.** A program installed as `/usr/local/bin/gh` reaches every caller, but
  it is a second GitHub shim beside `ghread`, and it shadows a binary by its position on `PATH`.
  claude-guard's `ghread-route` rule does the same job for a session's reads.
- **No intercepting proxy.** A proxy counts every request exactly and keeps the token out of a
  session. It needs TLS interception: a local CA that `gh`, Python and Node each trust through a
  different setting. Its outage is the outage it exists to prevent.
- **No identity per session.** An identity per session multiplies the quota, and GitHub's terms
  forbid sharing tokens for that purpose.
- **No webhook receiver.** It needs a public route and a state store. GitHub sends Projects events
  only for an organization's projects, so it could not see the board.
- **No GitHub App for the reads the lander makes.** An installation token has its own quota, and
  minting one needs an RS256 signature the standard library cannot make. The identity split keeps
  `claude` sessions out of the quota the lander spends.

## Issue and board state is read live

The repo does not keep a local copy of its issues, claims or Project board, and refreshes none by
diffs. The operator asked for the measurement and ruled on 2026-11-26.

**What a local copy could save is small.** Each figure is an upper bound per day:

- **Quota:** about 1,280 GraphQL points of 120,000.
- **Wall time:** about 3 minutes across the agents' `findings.py next`, `list` and `claims` runs.
- **Tokens:** none from a cache, because the command prints the same answer.
- **Shared reads:** few. Of 383 runs, 27 came within 15 seconds of another session's run.

**The state is smaller than a diff of it.** The register is one page over REST, and a `since=`
read covering one day is as large, because it carries closed issues and pull requests too.

**A copy would also be wrong in ways GitHub does not signal.** A cross-reference and a board edit
do not move an issue's `updated_at`. A comment does move it, so a new claim does. A blocker that
closes changes nothing on the issue it blocked, so a copy would keep hiding an issue that has just
become free. A probe on 2026-12-03 read `updated_at` after each of these changes:

| Change | Moves the issue's `updated_at` | Moves the other issue's `updated_at` |
|---|---|---|
| Label added | Yes | — |
| Label removed | Yes | — |
| Milestone set | Yes | — |
| Issue type set | Yes | — |
| Sub-issue added, on the parent | No | No, on the child |
| Sub-issue removed, on the parent | No | No, on the child |
| Blocked-by link added, on the blocked issue | No | No, on the blocker |
| The blocker closes | Yes, on the blocker | No, on the blocked issue |

GitHub documents its repository events API as 30 seconds to 6 hours behind. It does not redeliver
a failed webhook.

A claim decides who works an issue, and the earliest `Claim:` comment wins
([the claim record](../../claude/sessions/issue-claiming-and-fanout.md#the-claim-record)). A cached
claim is therefore a race, so every option kept the claim reads live. The options weighed were a
shared reader writing a snapshot, a git-backed mirror, a webhook store and a 15-second shared
read. Each cost more code than it saved. A `cc-wait` source that declares `remote` still shares one
read per interval among its waiters.

**Revisit** when open `claude` issues pass 100, so that the list takes two pages. Also revisit when
a GraphQL window reaches 50% on two different days and no runaway session explains it.

## Why it works this way

- **2026-11-14:** the operator's account ran out of `graphql`, not `core`, with 39 live sessions,
  and nothing could say which session spent it.
- **2026-11-14:** a backfill sent about 130 project-board writes in a few seconds, and GitHub
  refused GraphQL for every session on the login for about 5 minutes. Pace bulk writes, such as
  batches of 10 with an 8-second pause.
- **2026-11-18:** one poller that ran once a minute in every session spent 35,697 calls over two
  days. A per-session poll multiplies by the session count.
