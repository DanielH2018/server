# CrowdSec record — the incidents, the measurements and the start without the internet

Working-out moved off `k8s/roles/crowdsec/CLAUDE.md`, which a session reads on
every touch of the WAF. The role doc keeps the rules; this page keeps the incident each rule was
written after, the measurements behind the numbers, how CrowdSec starts without the internet, and
what the removed Metabase dashboard showed.

This page is the one home for CrowdSec provenance: its issue tags and dates stay here so that the
role doc and the other edge docs can drop theirs.

## The parser whitelist the remote allowlist supersedes

`crowdsec-trusted-remote-whitelist.yaml` is a parser whitelist of pinned /32s, written before
`remote-ips` existed. It is kept as the fallback: with the cron live its entries are redundant, not
wrong, so leaving it in place costs nothing and removing it would drop the only exemption that
survives a broken cron.

## Why the ban gate waits on a pull rather than a timer

Until #2752 the gate probed on a fixed 80s timer. On 2026-09-27 that failed a 58-service deploy
with eight 302s, then passed on a re-run. The decision had landed at LAPI at 12:25:18Z, but the
Traefik bouncer made no stream pull from 12:22:24Z to 12:32:24Z. That was the plugin's
metrics-ticker stall, which `metricsUpdateIntervalSeconds: 0` turns off; the `DECIDED: no
usage-metrics ticker` comment in `k8s/roles/traefik/builder_lib/middlewares.py` has the
evidence.

LAPI records bouncer pulls on an auto-created `k8straefik@<pod IP>` row, one per Traefik pod IP.
The base `k8straefik` row never pulls, so the gate reads every `k8straefik` and `k8straefik@*`
row. Reading only the base row failed the gate's first live run, after the pull it waited for had
already happened.

Before the check-mode guard, check mode ran the ban probe against an un-banned host and burned
all eight retries on every `--check` of this role. A dry run that always reports red trains an
operator to skip the check, which is the one step a change to production state needed first.

## The probe's 403 at a LAPI roll was the gate's own ban (#5761)

daniel-pi's edge probe recorded `http=403` at 2026-10-19T01:07:09Z, two minutes after the LAPI
pod started at 01:05:19. #5761 read it as a restart window, possibly AppSec answering with an
error while it loaded rules, which `crowdsecAppsecFailureBlock` turns into a 403. The record
measured on 2026-10-28 refutes that. The 403 was the slice-6 ban gate's own ban on the Pi:

```text
time="2026-10-18T20:05:54-05:00" level=info msg="(localhost/cscli) slice6-gate by ip 10.0.0.139 : 15m ban on Ip 10.0.0.139" module=db
time="2026-10-18T20:06:39-05:00" level=info msg="127.0.0.1 - [...] \"DELETE /v1/decisions?ip=10.0.0.139 HTTP/1.1 200 [...]" module=lapi
```

The ban started at 01:05:54Z and was lifted at 01:06:39Z. The probe's 302 at 01:06:06Z and
its 403 at 01:07:09Z both fit, because the bouncer runs in stream mode at
`updateIntervalSeconds: 60`. A ban reaches the edge only at the next pull, and so does its
lift. Traefik's access log shows the same thing from the other side. Every 403 the edge served
from 01:06 to 01:07 went to `10.0.0.139`: ten to `loki-homelab.local` and five to
`jellyfin.local`. The issue counted 13 edge 403s in the 30 minutes around the roll, and this
query found 15 there, every one of them to the Pi.

The same mapping holds for every increment of the probe counter
(`loki_process_custom_crowdsec_edge_probe_total{status="403"}`) from 2026-10-19 to 2026-10-28.
Each one follows a ban on `10.0.0.139` in the LAPI log, issued either by `slice6-gate` (the
deploy-time gate) or by `crowdsec-verify` (the Job). The times are UTC, and a counter time is the
scrape after the probe line:

| Ban issued | By | Probe 403 counted |
|---|---|---|
| 10-19 01:05:54 | `slice6-gate` | 01:07:09 (the probe line) |
| 10-19 01:40:28 | `slice6-gate` | 01:42 |
| 10-19 12:03:38 | `slice6-gate` | 12:05 |
| 10-21 23:27:26 | `crowdsec-verify` | 23:29 |
| 10-23 21:20:42, 21:24:45, 21:41:25 | `crowdsec-verify` (three runs) | 21:23, 21:26, 21:27, 21:42 |
| 10-25 13:14:04 | `crowdsec-verify` | 13:15, 13:16 |

Three observations rule out an AppSec failure window:

- **Only the banned address was refused.** During the 10-23 21:20 run, the edge answered
  `10.0.0.139` 403 46 times in ten minutes. In the same ten minutes it served a public client
  200, 304 and 307, and served in-cluster clients 200 and 302. AppSec
  inspects every client's request, so its failure-block would have refused other clients too.
- **The refusals were cache hits.** Their `Duration` was 0.2 to 0.5 ms, too short for a round
  trip to the AppSec engine.
- **A LAPI restart with no ban produced no 403.** The CrowdSec pod restarted at
  2026-10-25T07:41:23Z, beside a Traefik restart at 07:41:21, and nothing banned the Pi until
  13:14. Traefik's access log holds no 403 for any client from 07:00 to 08:30, and the probe
  counter did not move. That is one sample, and Traefik restarting alongside it means the
  bouncer started fresh against a starting LAPI.

**Decision:** `crowdsecAppsecFailureBlock` keeps its default of `true`. No restart window was
observed, so turning off the secure default would trade a measured protection for an
unmeasured risk. If a 403 to a client other than a banned one ever appears at a LAPI roll,
reopen this with that client's access-log lines. For `crowdsec-verify`, a 403 at a roll is the
enforcement result the Job reads, not noise. The Job starts after both the `crowdsec` and
`traefik` Kustomizations read Ready, and it bans the Pi itself.

## How the bouncer rows accumulate, and what the prune cannot do

LAPI authenticates a bouncer by its API-key hash and its client IP. When a known key arrives from
an IP with no row, LAPI creates `k8straefik@<ip>` and never touches the old row again. Each
Traefik restart brings a new pod IP, and by 2026-09-27 that had left 80 rows, each a valid
identity for the one key (#2762).

The `crowdsec-jobs` sidecar in the CrowdSec pod runs `files/bouncer_prune.py` hourly at minute
17, and the module runs `cscli bouncers prune -d 60m --force`. That includes the base
`k8straefik` row, which the image entrypoint re-adds from `BOUNCER_KEY_k8straefik` at the next
engine start. Until H2.4b the job was a daniel-box root cron, `crowdsec-prune-bouncers.sh`.

- `cscli bouncers delete k8straefik@<ip>` cannot do this. It exits 0 without deleting an
  auto-created row, and deleting the parent deletes every row that holds the key.
- Pruning the live row is harmless while another row holds the key: the next pull re-creates it
  and gets a full resync.
- Pruning the last row that holds the key makes LAPI answer 403 to the edge, which is why the
  module refuses to prune unless a `k8straefik*` row pulled in the last 50 minutes.

Each run logs one `crowdsec-bouncer-prune: status=<up|down> <summary>` line to the sidecar's
container log, taken from a second `cscli bouncers list` after the prune. It names the rows deleted, the count of `k8straefik` rows left and
the oldest `last_pull` among them; a refusal reads `status=down`. No alert reads that line,
because a failed run only lets rows accumulate until the next run succeeds. To stop pruning,
delete the `crowdsec-bouncer-prune` row from `JOBS` in `files/crowdsec_jobs.py` and deploy
the `crowdsec` tag.

## The partial-line read behind `UnmarshalJSON : unexpected end of JSON input`

The agent sidecar in the traefik pod logs this against a Traefik access-log line cut at a random
offset, 150 to 900-plus bytes in and never at a fixed ceiling. It is not the acquisition buffer
and not the rotate sidecar: the agent tails through `nxadm/tail` without `CompleteLines`, so when
the tailer reaches EOF in the middle of a line Traefik is still writing, the library emits the
partial line, then seeks to the end of the file. The partial line fails the traefik parser with
this error. The remainder arrives as a second line that does not start with `{` and is dropped
silently, or is skipped by the seek.

Each occurrence is one request the WAF never sees, and the error count is a lower bound —
upstream's second data point measured 389 lines lost against 168 errors. Measured 2026-09-21 over
24h: 94,043 requests served, 51 errors, 59 parser failures, about 0.05% of the edge's traffic. The
same tailer reads `authelia.log` and both nodes' `auth.log`, and a partial syslog line fails the
parser with no error at all, so nothing here can count that loss.

Nothing in this repo fixes it. `CompleteLines` is not an `acquis.yaml` key, Traefik's
`bufferingSize` batches entries into a channel and still writes one line per call, and
`poll_without_inotify` only changes when the reader wakes. The fix is
`crowdsecurity/crowdsec#4678`, which sets `CompleteLines: true`. Upstream merged it on
2026-10-19, and v1.8.2 is the first release that carries it. The v1.8.2 source release was
published on 2026-10-26. Upstream publishes the Docker image through a separate, manually
dispatched workflow (`publish-docker-release.yml`). On 2026-10-28 neither Docker Hub nor GHCR
carried a v1.8.2 image. For comparison, the v1.8.1 image was published 100 minutes after its
release. Docker Hub carried the v1.8.2 image by 2026-11-01, and #2124 moved
the image pin to it that day, ahead of Renovate's 7-day soak. Between v1.8.1 and v1.8.2
the image's Dockerfile changed only its Go base image, so the build that links `cscli`
statically is unchanged. Building a patched image through `k8s/image-builder` was rejected: it would take the WAF
binary out of Renovate's view for a 0.05% loss.

## The Metabase dashboard was removed (2026-08-22)

**HISTORY — the Metabase sidecar.** The engine pod carried a Metabase sidecar, a `metabase-seed` initContainer and an Authelia-gated `crowdsec.local.<domain>` route until 2026-08-22. Its startupProbe withheld the `crowdsec` Service endpoints that front LAPI and AppSec (observed 2026-08-16: LAPI serving while the pod sat 1/2 with no endpoints), and the four Security-folder Grafana boards already covered its aggregate view.

**What was lost has no Grafana equivalent.** Metabase read the LAPI's `decisions` and `alerts` tables
directly, so it showed what Prometheus has no label for: per-IP identity, geography, ASN, decision
origin and row-level tables. Loki is not a substitute, because the engine's alert insertions never
reach pod stdout (verified over 7 days against a DB holding 424 alerts younger than that). Use
`cscli decisions list` and `cscli alerts list` for per-ban detail. Upstream
`crowdsecurity/grafana-dashboards` is Prometheus-only and ships the same panel set this repo
already carries, so it cannot fill the gap either.

## How CrowdSec starts without the internet (#13245)

Upstream's entrypoint, `/docker_start.sh`, makes three kinds of call at every start, and exits 1
when one fails: it asks `version.crowdsec.net` which hub branch matches its release, it fetches
the hub's index, rules and data files, and it registers the engine at `api.crowdsec.net`. Every
pod that runs CrowdSec mounts an empty `/etc/crowdsec`, so every pod start made all three.

`k8s/roles/crowdsec/templates/Dockerfile.j2` bakes the rules and data files into the image, and
`k8s/roles/crowdsec/files/crowdsec-start.sh` makes the calls before upstream's entrypoint runs.
An online start therefore still runs the hub's newest rules. The hub and the Central API fail
and recover apart: the container starts without the one that fails, tries it again each minute, and
reloads CrowdSec when it succeeds.

**What the test measured.** It ran the rendered roles and Traefik with its shipped plugin on a
throwaway `kind` cluster on 2026-12-24
([run 51616965568](https://github.com/DanielH2018/server/actions/runs/51616965568)). The image
held rules and data files two months old.

| State | Engine up | Readers up and parsing | Edge | Engine's rules |
|---|---|---|---|---|
| Online, cold start | 8 s | 19 to 48 s | 200, AppSec probe 403 | the hub's newest, 322 items |
| Every packet out dropped, containers of the joined pods restarted | 14 s | 35 to 50 s | 200, AppSec probe 403 | the hub's newest, 322 items |
| Every packet out dropped, new pods | 66 s | 103 to 113 s | 200, banned 403 for 13 minutes, AppSec probe 403 | baked, 310 items |
| No DNS either, new pods, empty database | 29 s | 40 to 59 s | 200, banned 403, AppSec probe 403 | baked, 310 items |
| Internet back, no pod touched | reloaded in 15 s | reloaded in 29 to 45 s | 200 throughout, banned 403 | the hub's newest, 322 items |

The engine joined the Central API on its own in the last row, in a reload after the one that
loaded the rules. Peak memory was 186 MiB in a reader, whose limit is 256 MiB, and 206 MiB in the
engine, whose limit is 512 MiB.

**Faults that running it found**, each with what the script does about it:

- **An older baked collection blocks the upgrade.** `cscli` calls an installed collection
  `tainted` when the newest index no longer lists its version, and then leaves it alone. The
  engine ran 222 in-band AppSec rules where a fresh start ran 231. `install_rules` therefore
  removes the installed links and installs from the newest index.
- **An image more than a week old could not refresh its data files.** Upstream's entrypoint
  links them out of the image. `cscli` re-checks a data file older than that, and failed with
  `chtimes /var/lib/crowdsec/data/GeoLite2-City.mmdb: read-only file system`, which kept the
  start on the baked rules. The script copies the data files into the volume instead. The copy
  is also what lets a non-root reader open them.
- **A joined engine could not restart offline.** CrowdSec exits with `api server init: unable to
  run local API: authenticate watcher` when it holds Central API credentials and cannot log in. A
  container restart keeps `/etc/crowdsec`, so an engine that had joined kept them. The script hands
  CrowdSec the credentials only after a login has worked.

**HISTORY — what the image replaced.** The traefik and authelia pods each ran two root init
containers, `crowdsec-hub-install` and `crowdsec-data-install`, because the upstream image's hub
tree and data files are root-only. The first printed `chmod: /etc/crowdsec/hub: Operation not
permitted` and `hub stage incomplete` on every start, so a real partial copy would have looked the
same.

The image makes both trees world-readable, so each pod keeps one CrowdSec init container.
`crowdsec-config-install` writes the acquisition, the whitelists and the log file, all as the pod
uid. A failed write fails the pod, because a reader with no acquisition watches nothing.

To verify a deploy of either host role, read `up{job="crowdsec-traefik-agent"}` or
`up{job="crowdsec-authelia-agent"}`. Pod readiness and the restart count both read healthy while the
agent keeps failing, for the reason in the next section.

## A sidecar that crash-loops takes its host app out of the Service

A container is Ready only while it runs, whatever probes it carries, and one container that is not
Ready makes its pod not Ready. Measured 2026-12-24 on a throwaway `kind` cluster at Kubernetes
v1.37.0 ([run 51472892828](https://github.com/DanielH2018/server/actions/runs/51472892828)). Each
pod held a healthy web server and a second container with no readinessProbe, sampled every 2s for
about 6 minutes. The reader pods used the init containers and sidecar the roles render, with no DNS
or no engine:

| Second container | Pod Ready | Restarts |
|---|---|---|
| `exit 1` in a loop | 1% of samples | 6 |
| Traefik's reader, restarted by the kubelet | 31% | 5 |
| Traefik's reader, restarted in its container, with a `livenessProbe` on `cscli lapi status` | 61% | 6 |
| Either reader, restarted in its container, with no `livenessProbe` | every sample after the first | 0 |

The live cluster showed the same effect once: a crash-looping reader took Authelia out of its
Service and broke SSO for about 17 minutes
(`docs/adr/background/networkpolicy-slice-answers.md`).

The Service had no ready endpoint whenever the pod was not Ready. The share falls the longer a
failure lasts, because the kubelet's backoff grows to 5 minutes.

So `scripts/renderer/builders/crowdsec.py:sidecar` starts the agent again inside its running
container, 30s after each exit, and logs a line that holds `starting it again`. It carries no
`livenessProbe`. `cscli lapi status` logs in to the engine from a process of its own, so it fails when
the engine is down and says nothing about the agent. The test's probe ran every 10s, so that row's
kills came faster than a 60s probe's would.

In the same run both readers started without a container restart once a late engine came up, and
their heartbeats resumed after the engine was gone for two and a half minutes. A stopped pod was
gone within 2s.

The exportarr sidecar of Sonarr, Radarr, Lidarr and Prowlarr runs under the same script,
`scripts/renderer/builders/workload.py:restart_in_place`. A second run on the same `kind` version
([run 51518552120](https://github.com/DanielH2018/server/actions/runs/51518552120)) gave it a
malformed API key. The pod was Ready, with a Service endpoint, in 120 of 120 samples and had no
restart. exportarr's own image, restarted by the kubelet on the same key, was Ready in none and
restarted 6 times.

The restart alerts and the deploy's health gate do not see a reader that keeps failing.
`ScrapeTargetDown` does, by its rule and the scrape config rather than by this test. An agent whose
start fails before `crowdsec` runs serves nothing on 6060. So `up` reads 0 for
the jobs `crowdsec-traefik-agent` and `crowdsec-authelia-agent`, and the rule fires after 10
minutes. With the engine down, `crowdsec` runs briefly before it exits and may answer a scrape. The
engine's own `ScrapeTargetDown` pages for that case.

## What a sidecar scrape job needs, and three dashboard findings

Pod-role service discovery emits a target per *declared* `containerPort`, so each CrowdSec sidecar
declares 6060 (`k8s/roles/traefik/builder_lib/deployment.py:deployment`,
`k8s/roles/authelia/builder.py`). A NetworkPolicy also admits
`prometheus` to that port. Either one missing gives a job that discovers nothing or reads
`up == 0` forever, both indistinguishable from the job nobody added.

Until #4088 the grant was a hand-written rule in each pod's own policy. It now renders from
`crowdsec_k8s_sidecar_agents`, one policy per app, in
`k8s/roles/netpol-baseline/builder.py:crowdsec_sidecars`.

**The netpol grant is a `from` item of its own, not a port appended to an existing rule.** A
NetworkPolicy rule ANDs its `from` with its `ports`, so adding 6060 to authelia's traefik-to-9091
rule would have admitted *traefik* to the agent's metrics and `prometheus` to nothing (#1706). It
reads like a grant in a diff. traefik's own policy already had a `prometheus` `from` item for :8080,
which is why #1694 there was a one-line port addition and #1706 here was not. The derived policy
carries the grant as its only rule, so it cannot take on another rule's caller.

Three findings the dashboards carry from this:

- A per-node selector on an engine or sidecar metric matches nothing, which is how `Alerts per
  Scenario` and `Bucket pour time` sat dead on the per-machine board (#1690).
- The overview board's agent tile is a ratio, `sum(up{job=~"crowdsec.*"}) / count(...)`, so 1
  means every agent reports whatever the fleet size. It plotted a raw count against a green step
  at 10, sized by the upstream for ten machines, so it read red on a healthy fleet of three and
  could never go green (#1709). The ratio has one blind spot: a
  job that disappears from service discovery leaves the survivors at N/N, so the tile answers "is
  an agent down," not "is an agent missing."
- `Bucket pour time` on the per-machine board reads `{job="crowdsec"}` — the engine's AppSec pours
  alone. The traefik sidecar's own pour series are excluded on purpose, because the panel legends
  by `le` only and two datasources would collide into one set of bars.
