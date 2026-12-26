# Uptime Robot Monitors

Uptime Robot watches two public hostnames from outside the house. It is the one alerting system here
that can tell whether the outside world reaches the homelab: DNS, Cloudflare, the public route and
the WAN link. Alertmanager pages from inside the cluster, and
[Healthchecks.io](healthchecks-io-deadman.md) catches silence.

**Nothing here is managed as code.** Every monitor was created by hand in the console at
<https://dashboard.uptimerobot.com>, and this page is the only record of its settings. A change made
in the console leaves no trace in git.

If an Uptime Robot alert arrives, the public route to that service is failing: check DNS, Cloudflare,
the WAN link and Traefik. If `UptimeRobotMonitorMissing` pages, a documented monitor is missing or
paused.

## When `UptimeRobotMonitorMissing` fires

1. Read which monitor the page names. `the monitor list` means the API refused the request or
   returned a partial page, which points at the key or at Uptime Robot, not at a monitor.
2. Open <https://dashboard.uptimerobot.com>. Resume a paused monitor, or re-create a deleted
   one with the target and keyword rule from the table below.
3. A re-created monitor gets a different id. Change the id in the table below, in
   `monitor_bridge_uptime_robot_monitors` (`k8s/roles/monitor-bridge/defaults/main.yml`) and in
   every runbook that cites it, in one PR.
4. To retire a monitor on purpose, remove its row from the table and from that list in one PR.

## What is configured

| Monitor | Id | Target | Keyword |
|---|---|---|---|
| Auth Health | `803868101` | `https://auth.daniel-hunter.com/api/health` | `"status":"OK"` must exist |
| Jellyfin Health | `803868270` | `https://jellyfin.daniel-hunter.com/health` | `Healthy` must exist |

Both are **keyword** monitors with **case sensitivity ON**. Neither response is edge-cached, so both
monitors read the origin rather than a Cloudflare copy that could stay green through an outage.

`Auth Health` is also the off-site backstop for a total failure of in-house monitoring. It exercises
DNS, Cloudflare, Traefik, TLS and Authelia, the sign-on gate that every authenticated service depends
on. `Jellyfin Health` exists because remote streaming is Jellyfin's purpose.

### Why Jellyfin's keyword must be case-sensitive

**`Unhealthy` contains `healthy`.** Jellyfin's `/health` body is `Healthy`, `Degraded` or
`Unhealthy`. A case-insensitive must-exist keyword `Healthy` matches inside `Unhealthy` and holds the
monitor green through the fault it exists to catch. Keep case sensitivity ON. If Uptime Robot removes
the toggle, change the monitor to `Unhealthy` **must not exist**.

`Auth Health` does not share the hazard, because Authelia answers a failure with `{"status":"KO"}`.

`/health` is better than Jellyfin's root, which only redirects: it asserts that the application's own
health checks passed.

## Choosing what to monitor

- **Keep the monitor count small.** Uptime Robot has no "alert after N failures" setting. Its retries
  cover seconds, not the minutes a restart takes, so every monitor behind the ingress alerts on a
  restart. A restart costs two alerts.
- **A delay before notifying is a paid feature**: a per-contact setting under *show advanced
  options*.
- **What two monitors give up.** If one other service's public route breaks while the edge stays
  healthy, nothing external notices. That is rare, because every route renders from
  `scripts/renderer/builders/edge.py:ingressroutes` and they break together far more often. The
  `blackbox-ingress` job probes each service from inside.
- **Do not probe a service behind Authelia.** The probe sees only Authelia's 302, which proves the
  edge routes and nothing more. `homepage` is such a service.
- **Do not aim a keyword monitor at Authelia's portal page.** The login page is a JavaScript app, and
  Uptime Robot fetches raw HTML without running it. Use `/api/health`.

## Checking the console against this file

Two checks read the monitor table above.

- **monitor-bridge's `uptime_robot_monitors` check asks Uptime Robot's `getMonitors` API once a day
  and pages.** The check (`k8s/roles/monitor-bridge/files/checks/uptime_robot.py`) caches a success
  for `UPTIME_ROBOT_PROBE_INTERVAL_S`, a day. It never caches a failure, so it asks again every
  300-second cycle and clears one cycle after the console is fixed. A missing or paused monitor, a
  refused request or a partial page turns the check down, and `UptimeRobotMonitorMissing` pages as a
  warning that names each monitor. A WAN outage suppresses it, so that pages once.
- **`tests/repo/docs/test_uptime_robot_keywords.py` checks each keyword rule against the live public
  endpoint.** It runs on demand (`uv run pytest -m ui -k uptime_robot`), never in CI, and cannot see
  the console.

A monitor that is down is not a failure to the API checks, because Uptime Robot pages on that itself.

**`uv run python scripts/diagnostics/probe.py uptime-robot` asks on demand.** It exits 1 when a
documented id is missing or paused, and 75 when it could not read the API or got a partial page. It
decrypts the key itself, so only the operator can run it.

To read the scheduled check's last verdict, run
`uv run python scripts/diagnostics/probe.py monitors --checks uptime_robot_monitors`.

### The table and its copy

The table above is the source of truth. `scripts/diagnostics/probe_lib/uptime_robot.py` parses it,
and the keyword test reads the same rows. The bridge pod carries no checkout, so it reads the ids and
names from `monitor_bridge_uptime_robot_monitors`, rendered into its environment.
`k8s/roles/monitor-bridge/tests/check_bodies/test_check_uptime_robot.py::test_the_rendered_monitor_list_is_the_docs_table`
fails when that list and the table differ.

### The key

Both API readers use the SOPS key `uptimerobot_api_key`. The bridge reads it from a file mounted from
the `monitor-bridge-credentials` Secret and sends it in the POST body, and the probe feeds it to curl
on stdin, so it reaches neither a URL nor argv.

**It is the read-only key** (Dashboard → Integrations & API → API → Read-Only API Key). It serves
every `get*` method and changes nothing. The account's main key can edit and delete monitors, which
neither reader needs. To rotate it (**operator-only**), follow `docs/deploy/secret-rotation.md`,
*Rotating a value the cluster reads*. Landing the PR rolls monitor-bridge.

## Why it works this way

- **2026-08-30.** One restart sent four alerts for one 8m35s outage, so four monitors became two.
- **2026-08-30.** A recovery runbook's backstop monitor turned out to have been deleted at some
  unrecorded time. The daily check of the ids exists so that cannot repeat unnoticed.
