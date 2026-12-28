# `hosts/components/host-pod-egress`

Records which host programs open connections to pod and Service addresses on daniel-box and
daniel-server, so a rule can hold them to the ones in use. It does so in `table inet
host_pod_egress`, which touches no other table. Its rules match every user but uid 0.

The agent user reads the homelab log store, not the session telemetry store. Its
new TCP connections to a pod on 3100 or 3200 get a reset
(`hosts/lib/tests/components/test_host_pod_egress_component.py::test_only_the_agent_user_is_refused_and_only_the_telemetry_ports`).
`probe.py loki-query` reads loki-homelab through Traefik, so it still works. `otelq`'s log and
trace reads, `probe.py claude-spend` and `probe.py loki-query --loki observability` do not work as
that user. Its telemetry export to 127.0.0.1:4317 and its Prometheus reads are untouched.

## Reading the record

The set `seen` holds each connection for 30 days, and a reboot empties it. So each entry also goes
to syslog once, under the tag `host-pod-egress`: hourly, and when the loader unit stops.
loki-homelab keeps it for 31 days. Read it from the day the component was deployed:

```sh
uv run python scripts/diagnostics/probe.py loki-query \
  '{job="syslog", program="host-pod-egress"} |= "reached "' --since <date> --limit 5000
```

An entry is written once. To write every live entry again, an operator deletes
`/var/lib/homelab-host-pod-egress/logged`.

## Ways out

- **In git:** set `host_pod_egress_enabled: false` in the host's `vars.yml`. The package then ships
  a ruleset that deletes the table, and reconcile reloads the unit. Dropping the component from
  `package.yml` leaves the table loaded until the next boot.
- **By hand, at once (operator-only):** `sudo nft delete table inet host_pod_egress`. The next
  start or reload of `homelab-host-pod-egress.service` loads it again.

`rootq nft` prints the table with its names masked. Find it by the rule that names `3100, 3200`,
whose counter counts the refused connections. The rule above it is the record's.

## Autonomous-role contract (the timer logs and reports with no human in the loop)

- **Scope / exclusions:** one pass an hour. It reads `table inet host_pod_egress`, writes new
  entries to syslog and writes the `host-pod-egress` textfile. It changes no rule.
- **Mode (explicit and reversible):** `host_pod_egress_enabled` in the host's `vars.yml`.
- **Authoritative sources:** `nft -j list table inet host_pod_egress`.
- **Abort valves:** none needed. The pass writes only its textfile and its list of logged lines.
- **Required evidence, every run:** the `host-pod-egress` textfile. `CheckFailed` and
  `CheckNotReporting` read it, so a table that failed to load shows.
- **Next-run review:** read `journalctl -t host-pod-egress` on the node. It names a missing table
  or rule, and lists each new entry.
