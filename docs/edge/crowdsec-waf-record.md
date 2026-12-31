# CrowdSec Firewall

CrowdSec is the firewall in front of Traefik. Its engine reads what the agents report, decides which
addresses to ban, and inspects requests for attacks (AppSec). A Traefik plugin, the bouncer, asks the
engine and refuses banned addresses. One agent runs beside Traefik, in the same pod, and reads its
log.

`k8s/roles/crowdsec/CLAUDE.md` holds the rules for editing the role and the jobs that run beside the
engine.

## Locked out

Every page answers `403 Forbidden`. Open one app by its `.local` name to tell the causes apart, for
example <span class="fqdn" data-host="homepage.local">homepage.local.&lt;domain&gt;</span>.

**The `.local` name opens.** CrowdSec has banned your public address. Use the `.local` names until the
ban ends, which takes 4 hours. To lift it at once:

1. Read the banned address on the Grafana board *CrowdSec bans*.
1. Run this on daniel-box, with that address:

    ```bash
    sudo k3s kubectl -n homelab exec deploy/crowdsec -c crowdsec -- cscli decisions delete --ip <ip>
    ```

1. Wait one minute, then open the page again.

**The `.local` name answers 403 too.** CrowdSec is down. Traefik refuses every page after about an hour
without an answer from it, so no web page helps. Connect with SSH and follow
[`CrowdSecDown`](../monitoring/alerting/alert-runbooks.md#crowdsecdown).

## How CrowdSec starts without the internet

The engine and the agent run one image. `k8s/roles/crowdsec/templates/Dockerfile.j2` bakes the
hub's rules and data files into it, so a container starts with no internet.
`k8s/roles/crowdsec/files/crowdsec-start.sh` runs before upstream's entrypoint and makes the
internet calls itself:

- With internet, a start runs the hub's newest rules.
- When the hub or the Central API fails, the container starts without it. It tries that one again
  each minute and reloads CrowdSec when it succeeds. The two fail and recover separately.
- The `crowdsecurity/crowdsec` upstream entrypoint, `/docker_start.sh`, exits when one of these
  calls fails. That is why the script makes them first.

The script also does three things that look unnecessary:

- **It removes the installed rule links and installs from the newest index.** `cscli` otherwise
  leaves an older baked collection alone once the index stops listing its version.
- **It copies the data files into the volume.** `cscli` cannot refresh a file through a link into
  the read-only image, and a non-root agent cannot open the original.
- **It gives CrowdSec the Central API credentials only after a login works.** CrowdSec exits when it
  holds credentials and cannot log in, and a restarted container keeps them.

A test on a throwaway `kind` cluster measured a start on 2026-12-24
([run 51616965568](https://github.com/DanielH2018/server/actions/runs/51616965568)). The image held
rules and data files two months old.

| State | Engine up | Agents up and parsing | Edge | Engine's rules |
|---|---|---|---|---|
| Online, cold start | 8 s | 19 to 48 s | 200, AppSec probe 403 | the hub's newest, 322 items |
| Every packet out dropped, containers restarted | 14 s | 35 to 50 s | 200, AppSec probe 403 | the hub's newest, 322 items |
| Every packet out dropped, new pods | 66 s | 103 to 113 s | 200, banned 403 for 13 minutes, AppSec probe 403 | baked, 310 items |
| No DNS either, new pods, empty database | 29 s | 40 to 59 s | 200, banned 403, AppSec probe 403 | baked, 310 items |
| Internet back, no pod touched | reloaded in 15 s | reloaded in 29 to 45 s | 200 throughout, banned 403 | the hub's newest, 322 items |

In the last row the engine joined the Central API in a later reload than the one that loaded the
rules. Peak memory was 186 MiB in an agent, against a 256 MiB limit, and 206 MiB in the engine,
against 512 MiB.

## After a deploy, check the agent

To verify a deploy of Traefik, read `up{job="crowdsec-traefik-agent"}`. Pod readiness and the
restart count both read healthy while the agent keeps failing. `ScrapeTargetDown` fires after 10
minutes of `up` reading 0.

The init container `crowdsec-config-install` writes the agent's acquisition file, its whitelist and
the app's log file, all as the pod's user. A failed write fails the pod, because an agent with no
acquisition file watches nothing.

## A sidecar that crash-loops takes its host app out of the Service

One container that is not Ready makes its whole pod not Ready, and the Service then has no endpoint
for the app. A crash-looping agent that sat beside Authelia did this and broke sign-in for about 17
minutes.

So `scripts/renderer/builders/crowdsec.py:sidecar` starts the agent again inside its running
container, 30 s after each exit. It logs a line that holds `starting it again`. The agent carries no
`livenessProbe`: `cscli lapi status` tests the engine and not the agent, so an engine outage would
kill the agent again and again.

A test on a throwaway `kind` cluster sampled each pod every 2 s for about 6 minutes on 2026-12-24
([run 51472892828](https://github.com/DanielH2018/server/actions/runs/51472892828)):

| Second container | Pod Ready | Restarts |
|---|---|---|
| `exit 1` in a loop | 1% of samples | 6 |
| Traefik's agent, restarted by the kubelet | 31% | 5 |
| Traefik's agent, restarted in its container, with a `livenessProbe` | 61% | 6 |
| Either agent, restarted in its container, with no `livenessProbe` | every sample after the first | 0 |

The test's probe ran every 10 s, so a slower probe would kill less often.

The exportarr sidecar of Sonarr, Radarr, Lidarr and Prowlarr runs under the same script,
`scripts/renderer/builders/workload.py:restart_in_place`. With a malformed API key, its pod stayed
Ready in 120 of 120 samples. Restarted by the kubelet on the same key, it was Ready in none
([run 51518552120](https://github.com/DanielH2018/server/actions/runs/51518552120)).

## Old bouncer rows

The engine identifies a bouncer by its API key and its IP address. Each Traefik restart brings a new
pod IP, so the engine adds a row named `<name>@<ip>` and never touches the old one. The name is
`k8straefik_<digest>`, after the key, or an earlier spelling an older row of that key carries.

The `crowdsec-jobs` sidecar runs `files/bouncer_prune.py` hourly at minute 17. It runs
`cscli bouncers prune -d 60m --force`.

- **`cscli bouncers delete <name>@<ip>` does not work.** It exits 0 without deleting the row,
  and deleting the parent deletes every row that holds the key.
- **Pruning the live row is harmless while another row holds the key.** The next pull creates it
  again and resends every ban.
- **Pruning the last row makes the engine answer 403 to Traefik.** The job therefore refuses to
  prune unless a `k8straefik` or `k8straefik_*` row pulled in the last 50 minutes. The image
  entrypoint adds the configured row again at each engine start.

Each run logs one `crowdsec-bouncer-prune: status=<up|down> <summary>` line. A refusal reads
`status=down`. No alert reads it, because a failed run only lets rows pile up until the next one. To
stop pruning, delete the `crowdsec-bouncer-prune` row from `JOBS` in `files/crowdsec_jobs.py` and
deploy the `crowdsec` tag.

## A 403 for the Pi at a deploy is the verify Job's ban

The `crowdsec-verify` Job bans daniel-pi0, checks that Traefik refuses it, and lifts the ban. A probe
on the Pi therefore records a 403 for a minute or two around a deploy. That is the proof that bans
work, not a fault.

A ban and its lift both reach Traefik only at the bouncer's next pull, up to 60 s later.

The bouncer also answers 403 when AppSec errors (`crowdsecAppsecFailureBlock`, left at its default
of `true`). No such window showed up at an engine restart. If a client other than a banned one gets
a 403 while the engine restarts, reopen that choice with the client's access-log lines.

## `UnmarshalJSON : unexpected end of JSON input` in an agent's log

The agent read a log line before Traefik finished writing it, and dropped the request. The engine
release the image pins carries the fix
([upstream pull request 4678](https://github.com/crowdsecurity/crowdsec/pull/4678), from v1.8.2), and nothing in
`acquis.yaml` can set it. A recurrence means the pinned image lost the fix. To check:

```bash
uv run python scripts/diagnostics/probe.py loki-query '{container="crowdsec-agent"} |= "UnmarshalJSON"' --since 24h
```

The command returns nothing while the fix holds.

## What a sidecar scrape job needs, and three dashboard findings

Another protected app needs a declared `containerPort` 6060 on its sidecar, or its job finds
nothing: Prometheus discovers one target per declared port. It needs no NetworkPolicy grant,
because the sidecar carries its host pod's labels and the namespace baseline admits `prometheus`
to every port.

Three rules for the CrowdSec dashboards:

- A per-node selector on an engine or sidecar metric matches nothing.
- The overview board's agent tile is a ratio,
  `sum(up{job=~"crowdsec.*"}) / count(up{job=~"crowdsec.*"})`, so 1 means every agent reports. It
  cannot see a job that disappears from service discovery.
- `Bucket pour time` on the per-machine board reads `{job="crowdsec"}`, the engine alone. The panel
  labels by `le` only, so two sources would collide in one set of bars.

## Details of a ban

The Grafana board *CrowdSec bans* lists each ban with its address, country, network, reason and
length. For the bans in force and where each came from, run `cscli decisions list` and
`cscli alerts list` in the engine container.

## Why it works this way

- **2026-09-27.** A fixed 80 s wait failed a deploy because the bouncer made no pull for 10 minutes.
  Its usage-metrics ticker stalled the pull, so `metricsUpdateIntervalSeconds: 0` turns the ticker
  off. The `DECIDED: no usage-metrics ticker` comment in
  `k8s/roles/traefik/defaults/main.yml` has the evidence.
- **2026-09-27.** Restarts had left 80 bouncer rows, each a valid identity for the one key. The
  hourly prune followed.
- **2026-10-28.** Every probe 403 over 10 days followed a ban on the Pi, the edge refused only the
  Pi, and an engine restart with no ban produced no 403. So `crowdsecAppsecFailureBlock` stays
  `true`.
- **2026-09-21.** The partial-line read lost about 0.05% of the edge's requests. A patched image
  build was rejected, because Renovate could not have tracked it.
- **2026-08-22.** The Metabase dashboard was removed. It delayed the engine's Service endpoints, and
  the Grafana boards already covered its totals.
