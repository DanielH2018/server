# crowdsec — WAF / behavioural bouncer in front of Traefik

CrowdSec LAPI plus remote agents. The LAPI pod's `lapi-register` initContainer registers the
agent machines and creates the two operator allowlists before the LAPI serves.

This file holds the rules; `docs/edge/crowdsec-waf-record.md` holds the record behind them: the
stalled bouncer pull, the partial-line measurements, the start without the internet, the removed
Metabase dashboard and the dashboard findings.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=crowdsec` gates the rollout
- **Images:** `ghcr.io/danielh2018/crowdsec` (built here), `python` (`k8s_python_image`),
  `alpine/k8s` (`k8s_kubectl_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claim:** `crowdsec-db` (no backup (listed in k3s_longhorn_nobackup_volumes))
<!-- /generated_from -->

## One image runs every CrowdSec container, and its baked rules let it start with no internet

The engine, the node agents and the traefik and authelia sidecars run the image
`k8s/roles/crowdsec/templates/Dockerfile.j2` builds: the upstream release its `FROM` line pins,
with the hub's rules and data files baked in. `k8s/roles/crowdsec/files/crowdsec-start.sh` is
its entrypoint. Its header describes the start, and
`k8s/roles/crowdsec/tests/test_jobs_image.py::test_the_engine_and_a_non_root_reader_start_and_parse_with_no_internet`
runs it on a network with no way out.

- **An online start runs the hub's newest rules**, as upstream's entrypoint does. When the hub
  or the Central API fails, or runs past its time limit, the container starts without it and tries
  that one again each minute. Each success reloads CrowdSec, which stops the LAPI for about 2
  seconds (`tests/services/crowdsec/test_crowdsec_start_goes_online.py`).
- **CrowdSec exits when it holds Central API credentials and cannot log in with them.** The script
  therefore keeps the engine's registration in `central_api_credentials.yaml`, and copies it to
  `online_api_credentials.yaml`, the file CrowdSec reads, only after a login has worked.
- **`CrowdsecRefreshFailing` pages after 2 hours of failed retries.** Loki's ruler reads the
  script's `still missing` line
  (`k8s/roles/loki-homelab/files/rules/homelab-logs.yaml`), because a container on old rules still
  serves its metrics.
- **To run another collection or parser, bake it too.** The names are
  `k8s/roles/crowdsec/defaults/main.yml:crowdsec_k8s_collections` and
  `k8s/roles/crowdsec/defaults/main.yml:crowdsec_k8s_baked_parsers`. A container that names a rule
  the image lacks exits when it starts offline, so
  `tests/services/crowdsec/test_crowdsec_image_bakes_every_rule.py` holds each container's list
  inside those two.
- **The baked rules are as old as the image.** The content tag does not cover what the hub
  serves, so they age until the next Renovate bump of the `FROM` line. A start runs them only
  while a call fails or runs past its limit. To refresh them sooner, move the tag (`k8s/roles/image-builder/CLAUDE.md`,
  *A package refresh that no pin moves*).
- **An image change rolls Traefik and Authelia too**, because both name the image through
  `image_builder_uses`. `land.sh` derives all three tags from a change to a file the image is
  built from (`scripts/renderer/renderer_lib/task_inputs.py:image_users`).
- **Read which rules a start took** with
  `probe.py loki-query '{container=~"crowdsec.*"} |= "crowdsec_start"'`. Each start prints one
  line, which says `the hub's newest rules` or `the rules it holds` and names what is `missing`.

## The `lapi-register` initContainer holds the LAPI down if it fails

Machine registration and the two allowlist creates run in the `lapi-register` initContainer of
`k8s/roles/crowdsec/builder_lib/engine.py:lapi_register`, against `crowdsec-db` before the LAPI
serves. cscli writes the SQLite file directly, and
`k8s/roles/crowdsec/tests/test_jobs_image.py::test_the_lapi_register_init_runs_against_a_fresh_database_with_no_lapi`
runs the rendered script in this role's image with no network. That module runs in
`.github/workflows/image-leg.yml`, which blocks no merge, so read its result on a pull request
that changes this role or either image pin. The script tolerates only an
allowlist that already exists. Any other failure leaves the pod in `Init:Error`, the LAPI out
of its Service for every bouncer, and the `crowdsec` Kustomization's wait red. Read
`kubectl -n homelab logs deploy/crowdsec -c lapi-register` first.

## Never `cscli bouncers delete k8straefik@<ip>`: LAPI adds a bouncer row per Traefik pod IP, and an hourly job prunes them

LAPI creates a `k8straefik@<pod IP>` row per new client IP, and every Traefik restart brings one.
The `crowdsec-jobs` sidecar runs `files/bouncer_prune.py` hourly to clear them. Two rules: **`cscli bouncers delete k8straefik@<ip>` is not the tool** (it exits 0 without
deleting, and deleting the parent takes every row holding the key), and **the module refuses to
prune unless a `k8straefik*` row pulled in the last 50 minutes**, because pruning the last row
makes LAPI answer 403 to the edge. Read a run with
`probe.py loki-query '{container="crowdsec-jobs"} |= "crowdsec-bouncer-prune"'`.

Any other client of the bouncer key would add rows too, and a fresh `last_pull` on one of them
would satisfy that survivor check while the edge is not pulling. traefik's bouncer-key
precheck sends `HEAD /v1/decisions` for that reason: LAPI answers a HEAD from the key's hash
alone, adding no row and stamping no `last_pull`. The `DECIDED:` note in
`k8s/roles/traefik/files/traefik_bouncer_key_precheck.py` cites the upstream code.

## The two operator allowlists, and how to unban yourself

Both are LAPI allowlists (`cscli allowlists`), each fed every 5 min, and an allowlisted address
raises no decision, local or CAPI. **`home-ips`** holds the home public IPv4 address and IPv6
/64, fed in two halves (below). **`remote-ips`** is `files/remote_allowlist.py`, run by
the `crowdsec-jobs` sidecar (below): a client address that got
a 2xx on an `authelia`-gated router, an IPv6 client as its /64
(`k8s/roles/crowdsec/files/remote_allowlist.py:entry_value`), kept 7 days, capped at
`k8s/roles/crowdsec/files/remote_allowlist.py:CAP` entries, which is what covers a VPN
exit or a phone. Its module docstring is the design.

**`remote-ips` never holds an address `home-ips` covers.** The job reads `home-ips` on every
run, skips a sighting inside it, and prunes a live entry inside it. Without that skip, rotating
home IPv6 privacy addresses fill the cap, the job refuses the operator's VPN exit, and CrowdSec
bans it.

To see what is exempt: `… exec deploy/crowdsec -c crowdsec -- cscli allowlists inspect
remote-ips` (or `home-ips`); to withdraw one, `… cscli allowlists remove remote-ips <ip>`. A
`home-ips` entry the job did not write is removed on its next run, because the job owns that
list whole.

**Neither list lifts a ban already in force**, and the remote job cannot see a banned address at
all — a 403 is not a 2xx — so the first burst from a new exit still bans it for up to the cron
period. To lift a ban by hand (a Claude session cannot; the read-only ServiceAccount is refused
`pods/exec`):

```bash
sudo k3s kubectl -n homelab exec deploy/crowdsec -c crowdsec -- cscli decisions delete --ip <ip>
```

## `UnmarshalJSON : unexpected end of JSON input` is a partial-line read the engine image fixes

The tailer read a Traefik access-log line before Traefik finished writing it. Each occurrence
was one request the WAF never saw, about 0.05% of traffic, and the syslog sources
(`k8s/roles/crowdsec/templates/config/node-agent-acquis.yaml.j2`) lost lines silently.

Only the engine binary fixes it. crowdsecurity/crowdsec#4678 sets `CompleteLines: true` on the
file datasource's tailer, and every release from v1.8.2 carries it. `CompleteLines` is not an
`acquis.yaml` key, so nothing in this repo can set it. The `FROM` line of
`k8s/roles/crowdsec/templates/Dockerfile.j2` pins a release carrying the fix.
A recurrence therefore means the pinned image lost the fix, not that a config changed.
`docs/edge/crowdsec-waf-record.md` has the measurements and the dates. To check, run
`probe.py loki-query '{container="crowdsec-agent"} |= "UnmarshalJSON"' --since 24h`, which
returns nothing while the fix holds.

## The authenticated-app whitelist keeps normal use from scoring

`files/crowdsec-authenticated-app-whitelist.yaml` is a parse-time whitelist that both agent
sidecars load into `s02-enrich`. It drops a Traefik access-log event when one named router's
backend answered behind its own authentication. Each rule keys on `OriginStatus`, which is 0
when Traefik answered without reaching the backend, so the bouncer's 403s, Authelia redirects
and the LiveSync gate's no-router 404s still score. Its header has the argument for each rule.
It covers what banned the operator from a fresh address before `remote-ips` could learn it:

- a stale Homepage tab's widget burst, which Homepage answers with 403s and 404s;
- LiveSync's existence checks, which CouchDB answers with 404s;
- a Jellyfin episode's stream segments, which trip `http-crawl-non_statics` on their own;
- qBittorrent's web UI polling `/api/v2/` after its own session expired, which qBittorrent
  answers with 403s and 404s.

The Traefik agent also installs the hub's `crowdsecurity/jellyfin-whitelist`, from
`k8s/roles/traefik/defaults/main.yml:traefik_k8s_agent_parsers`.
`tests/test_authenticated_app_whitelist.py` derives the router names from the render, so a
renamed route fails there rather than exempting nothing.

## Flux applies it, Traefik depends on it, and `crowdsec-prepull` pulls the engine images first

- **Traefik's entry declares `depends_on: [crowdsec]`**, so the LAPI is up before the bouncer
  that needs its credential.
- **The LAPI has no Traefik route.** Every agent and bouncer dials the `crowdsec` Service
  in-cluster. `disable_remote_lapi_registration` is set in `config.yaml.local`
  (`k8s/roles/crowdsec/builder_lib/config.py:config_secret`), so `POST /v1/watchers` answers only
  callers inside the pod. Every machine is added there, by `lapi-register` or the
  entrypoint's `cscli machines add`. `crowdsec-db` is on the no-backup tier because decisions
  expire and re-derive from logs.
- **The `crowdsec-prepull` Kustomization pulls the engine pod's three images before the
  `Recreate`**, so the LAPI serves through the pull (`flux_prepull_timeout` in
  `defaults/main.yml`). The pod's `nodeSelector` pins it to `k8s_primary_node`, and the
  Job copies that pin, so the images land on the node the pod runs on. The traefik and authelia
  pods are pinned to the same node and apply after `crowdsec`, so they find the image there. The
  node agent rolls one node at a time and pulls the image on daniel-server itself.

## The `crowdsec-jobs` sidecar runs four jobs beside the LAPI

`files/crowdsec_jobs.py` runs in the `crowdsec-jobs` container of the engine pod
(`k8s/roles/crowdsec/builder_lib/engine.py:jobs_sidecar`) and starts each job on a UTC schedule: the
remote allowlist every 5 minutes, the AppSec verify every 15, the bouncer prune at minute 17,
and the home allowlist every 5 minutes from minute 1. No daniel-box cron runs them. The operator
chose the sidecar over a `pods/exec` grant.

- **cscli in the sidecar is a copy of the engine's own**, made by the `jobs-cscli` initContainer
  from the engine's image. It reads the shared `/etc/crowdsec` (read-only) and `crowdsec-db`, so
  it sees the same database as the LAPI. It is statically linked at the pinned digest; recheck
  with `file` on the next bump of the image's `FROM` line.
- **`crowdsec-db` holds a `trace` link into the engine image's `/staging`**, which upstream's
  entrypoint makes, and the sidecar's image has no `/staging`. cscli creates its trace directory
  through that link on every call, so the sidecar mounts an emptyDir at
  `/staging/var/lib/crowdsec/data/trace`. Without it, every job failed with `mkdir
  /var/lib/crowdsec/data/trace: file exists`.
- **The scheduler is the jobs' wrapper.** It runs each job as a child process, kills one past its
  timeout, skips a slot whose previous run is still going, and prints `<UTC time> <pod>
  <tag>: status=<up|down> <summary>` to the container log, flushed per line. It exports the
  remote allowlist, AppSec verify and home allowlist verdicts as gauges on `/metrics` for the
  `pod-producers` rules.
  Read the jobs with `probe.py loki-query '{container="crowdsec-jobs"}'`.
- **Only the sidecar holds a Kubernetes token.** The pod does not automount one; a projected
  volume at `/var/run/crowdsec-jobs` reaches the sidecar alone, and `kubectl` finds it through
  the kubeconfig in the `crowdsec-jobs` ConfigMap. Its Role reads every homelab pod's log,
  which is why the engine container, which parses attacker-controlled requests, must not
  hold it.
- **A job edit restarts the LAPI.** The ConfigMap is part of the role's render, so the shared
  rollout restart rolls the whole pod.
- **A sidecar crash takes the LAPI out of its Service** until the container restarts, because
  pod Ready needs every container. The scheduler never exits on a job's failure, and its memory
  limit is twice the measured peak (`k8s/roles/crowdsec/defaults/main.yml:crowdsec_k8s_jobs_mem_limit`).
- **The sidecar exports three verdicts on `/metrics`.** `scripts/lib/check_exporter.py` serves `homelab_check_success`,
  `homelab_check_last_run_timestamp_seconds` and `homelab_check_deadline_seconds` per job tag,
  on the port of the `crowdsec-jobs` item in this role's `metrics` list. The sidecar's
  `/jobs` volume mounts it at `lib/check_exporter.py`. observability's `crowdsec-jobs` scrape job and the `pod-producers`
  rules read it, and netpol-baseline's Prometheus grant admits the port. autofix-bridge and
  monitor-bridge ship the same file, so an edit to it rolls three pods. Its module docstring
  names every transport of the `homelab_check_*` series.
- **Run a job by hand** (operator-only, the read-only ServiceAccount is refused `pods/exec`):
  `sudo k3s kubectl -n homelab exec deploy/crowdsec -c crowdsec-jobs -- python3
  /jobs/crowdsec_jobs.py --run crowdsec-appsec-verify`. It prints and exports as a scheduled run does.

## The home allowlist is a host-network lookup and a sidecar sync

The sidecar shares the pod's IPv4-only network, so it cannot see the home IPv6 /64. The
operator split the job in two:

- **The `crowdsec-home-ips` CronJob looks the addresses up.** It runs
  `k8s/roles/crowdsec/files/home_ips_discover.py` every 5 minutes
  (`k8s/roles/crowdsec/defaults/main.yml:crowdsec_k8s_home_ips_period_minutes`) on daniel-box
  with `hostNetwork: true` (`k8s/roles/crowdsec/builder_lib/jobs.py:home_ips_cronjob`). It takes
  the IPv4 address from ipify and the /64 from the host's global addresses in
  `/proc/net/if_inet6`. It writes both, with `looked_up_at`, into the `crowdsec-home-ips`
  ConfigMap
  (`k8s/roles/crowdsec/tests/test_home_ips_discover.py::test_a_good_run_writes_both_values_and_clears_both_errors`).
  Its ServiceAccount may `patch` that one ConfigMap and nothing else
  (`k8s/roles/crowdsec/builder_lib/jobs.py:home_ips_rbac`), and it runs no
  `cscli`. Flux runs it once per role revision as a gate Job in `crowdsec-verify`
  (`k8s/roles/crowdsec/defaults/main.yml:flux_cronjob_gates`).
- **The ConfigMap's `data` has one writer.** The role renders the object with no `data` keys
  (`k8s/roles/crowdsec/builder_lib/jobs.py:DECIDED: rendered with no`), so no apply owns a field
  the CronJob writes. Read it with `kubectl -n homelab get configmap crowdsec-home-ips -o yaml`.
- **The sidecar's `crowdsec-home-allowlist` job syncs the list.**
  `k8s/roles/crowdsec/files/home_allowlist.py`
  reads the ConfigMap and the stored entries (`cscli allowlists inspect home-ips`). For each
  family it adds the wanted value, then removes any other entry of that family
  (`k8s/roles/crowdsec/tests/test_home_allowlist.py::test_a_new_prefix_replaces_the_stored_one`).
- **An empty or failed lookup never removes a stored entry.** The CronJob then writes the
  family's `*_error` field and leaves its value alone, so the sidecar keeps the stored /64
  (`k8s/roles/crowdsec/tests/test_home_allowlist.py::test_a_failed_ipv6_lookup_keeps_the_stored_prefix_and_is_down`).
  The IPv4 half still syncs when IPv6 fails
  (`k8s/roles/crowdsec/tests/test_home_ips_discover.py::test_a_failed_ipv6_lookup_writes_its_error_and_leaves_the_stored_prefix`).
- **What the "CrowdSec Home Allowlist" tile means.** DOWN when `looked_up_at` is older than
  three CronJob periods (`k8s/roles/crowdsec/defaults/main.yml:crowdsec_k8s_home_ips_stale_after_seconds`,
  `k8s/roles/crowdsec/tests/test_home_allowlist.py::test_a_lookup_older_than_three_periods_is_down_and_writes_nothing`),
  so a dead discovery pages. DOWN when a lookup or a cscli call failed. UP with
  `skipped: WAN unreachable` when ipify failed and no WAN probe answered, because the WAN
  Reachable tile owns that fault
  (`k8s/roles/crowdsec/tests/test_home_allowlist.py::test_an_unreachable_wan_is_a_skip_not_a_fault`).
- **Two distinct global /64s fail the IPv6 lookup** rather than pick one
  (`k8s/roles/crowdsec/tests/test_home_ips_discover.py::test_two_distinct_prefixes_fail_the_lookup_rather_than_pick_one`).
  daniel-server held
  one /64 on 2026-10-18, mixing /64 SLAAC and /128 DHCPv6 addresses inside it. A second /64
  appearing on daniel-box reads as a DOWN naming the count.
- **Read it:** `probe.py loki-query '{container="crowdsec-jobs"} |= "crowdsec-home-allowlist"'`
  for the sync, and the newest `crowdsec-home-ips-*` Job's log for the lookup. The lookup's log
  line names each family's outcome and never an address.

## The `crowdsec-verify` Job proves the edge enforces a ban

`k8s/roles/crowdsec/builder.py:verify` writes the Job into `crowdsec-verify`, which depends on
the `crowdsec` and `traefik` Kustomizations, so a new Job starts after both new pods are Ready.
The `traefik` edge comes from `flux_verify_after` in `defaults/main.yml`. Without it the
Job raced traefik's `Recreate` roll, because traefik also depends on `crowdsec`. It could then
pass against the old Traefik pod, which still held a key the LAPI accepted. The edge orders a
run only when the Job is renamed, which is on every revision that rolls the crowdsec pod, a
bouncer-key rotation included. A revision that rolls Traefik alone keeps the completed Job, so
nothing re-proves the ban against that roll.

- **`files/crowdsec_verify.py` bans daniel-pi through LAPI's machine API**, with no
  `pods/exec`. It sends the same `POST /v1/alerts` that `cscli decisions add` sends, reads it
  back, and lifts it in a `finally`.
- **The edge's answer comes from Prometheus.** The `homelab-crowdsec-probe` timer on daniel-pi
  (`hosts/components/crowdsec-probe/`) probes the VIP every minute. The
  probe counts each answer as `loki_process_custom_crowdsec_edge_probe_total` by `status` in
  node_exporter's textfile directory, and Prometheus scrapes it as `node-pi`, a path that
  never crosses Traefik.
- **The channel check must name a job that scrapes the Pi.** `CHANNEL_UP` in
  `k8s/roles/crowdsec/files/crowdsec_verify.py` reads an `up` series, and while that series is
  absent every run waits out its grace and fails. An edit to the script renames the Job, so it
  runs in the promotion that carries the edit.
- **The gate's hop 2, the bouncer's pull, has no Job form.** The pinned LAPI serves no bouncer
  route to a machine, so a missing 403 names both causes, a pull that never came and an edge
  that does not consult the bouncer. To tell the two apart,
  read the LAPI log's `GET /v1/decisions/stream` lines from the traefik pod. They are absent
  when the plugin's metrics ticker stalled or the traefik pod cannot reach LAPI.
- **A 403 in the probe file at a roll is a ban on the Pi, not a restart window.**
  Every probe 403 from 2026-10-19 to 2026-10-28 follows a ban on `10.0.0.139` in the LAPI log,
  issued by a verify run. The edge refused only the Pi while it was banned,
  and a LAPI restart with no ban produced no 403 for any client. `crowdsecAppsecFailureBlock`
  therefore keeps its default of `true`. `docs/edge/crowdsec-waf-record.md` has the measurements.
- **The fence peers are in place.** netpol-baseline's LAPI fence admits `crowdsec-verify` on
  the LAPI port alone, and `prometheus-callers` admits it from `homelab`. The probe table's
  `crowdsec` and `prometheus` rows are their refused legs.
- **The spec carries a digest of the pod's roll inputs**, so every change that rolls the
  crowdsec pod renames the Job. The function's docstring lists the inputs.
- **The `lapi-register` initContainer registers the `crowdsec-verify` machine**, so the Job
  can log in. `tests/test_crowdsec_verify.py` holds the red fixtures, and
  `scripts/renderer/tests/manifests/test_renderer_job_census.py::test_the_live_bundle_passes_every_row`
  runs the Job census over the render.
- **The `crowdsec-home-ips` CronJob's one-off run is a second gate Job** in `crowdsec-verify`, from
  `flux_cronjob_gates` in `defaults/main.yml`. The Job keeps no ownerReference to the CronJob, so a
  scheduled firing can overlap it, and both patch the same ConfigMap with one lookup's values.
- **A Pi that Prometheus cannot scrape pauses the verdict, for a while.** While
  `CHANNEL_UP` is not 1, the script waits rather than bans, and a poll in the window
  that finds the scrape down does not count against it. `OUTAGE_GRACE_SECONDS` in
  `k8s/roles/crowdsec/builder.py:verify` bounds the waits. Past it the Job fails naming the channel,
  and the way out is `docs/recovery/drills/volume-snapshot-drills.md`, *A verify Job that failed for
  an environmental reason*: delete the Job, then clear the hold.
- **A failed Job holds the revision.** Any non-zero exit, a home-ips run's included, fails
  `crowdsec-verify`, and the soak does not pass.

## Every crowdsec agent runs on a read-only root, so the entrypoint writes only to volumes

The engine, the node agent and the agent sidecar in traefik and authelia
(`scripts/renderer/builders/crowdsec.py`) run the image's `crowdsec_start.sh`, which ends in
upstream's `docker_start.sh`. They copy the staged config into `/etc/crowdsec` and the data files
into `/var/lib/crowdsec/data`, download the hub's newer ones there, and edit YAML with `yq -i`,
which writes its temp file to `/tmp`.
Each of these containers therefore needs an emptyDir at `/etc/crowdsec` and at `/tmp`, and
the `crowdsec-entrypoint-write-paths-are-emptydirs` row holds all four workloads
(`tests/k8s/rendered_properties/_read_only_path_property_rows.py:CROWDSEC_ENTRYPOINTS`,
`tests/k8s/rendered_properties/_read_only_path_property_rows.py:CROWDSEC_WRITABLE_PATHS`).

One write still targets the image root. A Go panic writes its crash file through the
`/var/lib/crowdsec/data/trace` link into the image's `/staging`, and that write fails. The
stack still reaches the container log, so read a crash from Loki rather than the pod.

## Read the Prometheus job before writing a CrowdSec query, because `node` is not a CrowdSec label

Four CrowdSec containers run here and one job in
`k8s/roles/observability/templates/config/prometheus.yml.j2` covers each: `crowdsec` (the engine pod, LAPI
plus AppSec), `crowdsec-node-agents` (the DaemonSet), `crowdsec-traefik-agent` and
`crowdsec-authelia-agent` (the two sidecars). The `crowdsec` job renders from the `metrics`
item on this role's `containers_list` entry, which is also where the engine's `:6060` is
defined. The sidecar jobs render one per entry of
`k8s/vars.yml:crowdsec_k8s_sidecar_agents`, which the
`lapi-register` initContainer also reads; `crowdsec-node-agents` is hand-written.

Read the job before writing a CrowdSec query: `node` is not a CrowdSec label and only the
DaemonSet job attaches one, so a per-node selector on an engine or sidecar metric matches nothing
(ENFORCED by `tests/services/dashboards/test_dashboard_queries_match_this_clusters_labels.py`).

**A sidecar job also needs the pod's containerPort and a :6060 grant**, which netpol-baseline's
`k8s/roles/netpol-baseline/builder.py:crowdsec_sidecars` renders from the same map. ENFORCED by
`tests/k8s/workloads/test_crowdsec_sidecars_are_scraped.py`.
