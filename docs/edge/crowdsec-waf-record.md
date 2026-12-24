# CrowdSec record — the incidents, the measurements and the sidecar agent seeding

Working-out moved off `k8s/roles/crowdsec/CLAUDE.md`, which a session reads on
every touch of the WAF. The role doc keeps the rules; this page keeps the incident each rule was
written after, the measurements behind the numbers, how the traefik and authelia sidecar agents are
seeded, and what the removed Metabase dashboard showed.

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
`crowdsec_k8s_image` to it that day, ahead of Renovate's 7-day soak. Between v1.8.1 and v1.8.2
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

## Sidecar agent seeding

The traefik pod and the authelia pod each run a `crowdsec-agent` sidecar and three seeding init
containers, in the order `crowdsec-hub-install`, `crowdsec-config-install`, `crowdsec-data-install`.
The traefik pod renders them from `scripts/renderer/builders/crowdsec.py`, and authelia's builder
takes the same shapes from `scripts/renderer/builders/crowdsec.py`, so the order and the
tolerances hold for both, and a change to one is a change to both (#3741). Authelia's pod adds
`wait-for-redis` after these three, which `docs/edge/authelia-sessions-and-crowdsec-init.md` covers.

The image entrypoint opens with a "Populating configuration directory" step, an
`rsync -a --ignore-existing /staging/etc/crowdsec/* /etc/crowdsec` that runs under `set -e` and only
while `/etc/crowdsec/config.yaml` is absent. About twenty staged files are root-only: the LAPI and
online credentials and the bundled hub tree. A non-root agent therefore exits 23 on that rsync, and
its next start finds `config.yaml` and skips the block. That one failed start loses detection on
every roll. **HISTORY —** while the kubelet restarted the sidecar, it also failed every authelia
deploy's health gate, because `probe.py health` fails closed on any container restart inside its
180s window (#1173; traefik hit it first as #976). Each init container below works around one half
of that staging behaviour.

1. **`crowdsec-hub-install` runs first, as root with `CHOWN` and `DAC_READ_SEARCH`.** The rsync
   skips the staged hub tree, which is part of the exit 23 it tolerates, but it copies the parser
   configs, which are symlinks into that tree. `geoip-enrich.yaml` then resolved to a hub file that
   was never staged, and the agent dropped the parser once per parser-load pass with `Ignoring file …
   lstat /etc/crowdsec/hub/…: no such file or directory`. GeoIP enrichment stayed dead behind a
   healthy pod (#1211). This container copies the tree with `cp -a`, hands it to the pod uid with
   `chown -R`, and runs `chmod -R a+rX,u+w`. The agent's entrypoint writes into the tree on every
   start, so a root-owned copy fails with `permission denied` and exits the sidecar. The container
   ends in `exit 0`.
2. **`crowdsec-config-install` runs as the pod uid, never as root.** It runs the entrypoint's rsync
   itself so the sidecar finds `config.yaml` already present, then installs `acquis.yaml` and the
   whitelist parsers over the staged copies, and creates the log file the app must write. Root with
   `ALL` dropped cannot `chown`, so owning the file by creating it as the pod uid sidesteps the
   capability.
3. **`crowdsec-data-install` runs as root with `DAC_READ_SEARCH`.** The image ships its datafiles at
   `/staging/var/lib/crowdsec/data` mode 0600 root:root, and the entrypoint symlinks them into the
   data volume instead of copying. The non-root agent cannot read through the link, so GeoIP never
   initialises (`unable to open GeoLite2-City.mmdb: permission denied`) behind a 2/2 Running pod
   (#1177; traefik hit it first as #990). This container copies the files in world-readable, which
   defeats the symlink because the entrypoint's `[ ! -e ]` guard skips a name that already exists.
   It copies per file and ends in `exit 0`, so an unreadable file leaves that one name on the
   symlink path.

Hub-install and data-install are the pod's two `runAsUser: 0` containers. Each ends in `exit 0`
because both host pods roll under `Recreate`: the old pod is already gone, so a failing init
container takes the edge or SSO down for the whole homelab (the #986 outage) instead of costing one
parser.

**Hub-install must run before the rsync, or it no-ops silently.** The rsync recurses from the parent
listing, so it creates `/etc/crowdsec/hub` owned by the pod uid before it fails to read into it.
Root with `ALL` dropped cannot write into another uid's directory, because `DAC_READ_SEARCH` is
the read half of the override and `DAC_OVERRIDE` the write half. The copy would fail, `exit 0` would
swallow it, and the pod would come up with the warning intact. Going first, hub-install creates the
directory while the emptyDir is still empty, and the rsync's `--ignore-existing` then leaves those
files alone.

**Exit 23 is the only rsync status config-install tolerates.** A blanket `|| true` would start an
agent on a half-populated config with nothing saying so. The files exit 23 skips are the LAPI and
online credentials, which the agent regenerates on start. The `DECIDED:` marker on that tolerance in
the template was amended by #1211, not reversed: the skipped hub tree is not all re-downloaded by
`cscli hub update` before the parser load, which is why hub-install exists.

Three tests hold both pods to this:
`tests/services/crowdsec/test_crowdsec_config_install_seeds_staged_tree.py`,
`tests/services/crowdsec/test_crowdsec_optional.py` and
`tests/services/crowdsec/test_crowdsec_hub_install_stages_the_hub_tree.py`.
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
start fails before `crowdsec` runs, as it does offline, serves nothing on 6060. So `up` reads 0 for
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
