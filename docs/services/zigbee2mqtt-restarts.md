# Why the zigbee2mqtt container restarts

Loki holds three exit classes for 2026-10-15 to 2026-11-14. Loki lines carry pod-local time from
the `TZ` env, and alerts are UTC. `k8s/roles/zigbee2mqtt/CLAUDE.md` has what handles each one.

- *Coordinator socket reset.* The SLZB drops the link with `Port Error: read ECONNRESET`, Z2M
  logs `Adapter disconnected` and exits code 2, and the next start connects within 2 s. The
  device stays up. 8 events. `Z2M_WATCHDOG` in `k8s/roles/zigbee2mqtt/builder.py` restarts the
  stack in-process for these, so they do not count as container restarts.
- *Coordinator off the network.* `read ETIMEDOUT`, then `connect EHOSTUNREACH` for 11 to 42
  minutes, and a crash loop behind it (2026-10-18, 2026-10-27 twice, 2026-11-11). The SLZB's
  own `uptime` (`http://<slzb_ip>/ha_sensors`) reset at the end of the 2026-11-11 outage, so
  the device lost power or rebooted. Most of the restart count is these loops, and the fix is
  on the device side: its power and switch port. `ExtraProbeFailed` pages for them.
- *Broker not ready at first start.* `MQTT failed to connect` (`ECONNREFUSED` or `connack
  timeout`) right after a node event, one restart each, 6 events. The watchdog arms only
  after a successful first start, so it does not cover these. The `mqtt-broker-wait` init
  container does. It sends mosquitto an anonymous MQTT CONNECT and starts z2m only
  once a CONNACK comes back. A TCP wait would pass the `connack timeout` cases, where the
  port accepts before the broker answers. mosquitto refuses the anonymous login, and that
  refusal is the CONNACK, so the pod spec carries no credential. After 180 s the init
  container fails, and the pod shows `Init:CrashLoopBackOff`.

The adapter disconnects of December 2026 fall into the first two classes:

- *Coordinator socket reset*, 2026-12-05 14:18 UTC and 2026-12-18 23:36 UTC. Z2M was back within
  5 s each time. The SLZB's `uptime` shows no reboot at the second.
- *Coordinator off the network*, 2026-12-16 18:01 UTC. `connect EHOSTUNREACH` followed until Z2M
  reconnected at 18:13. The SLZB's `uptime`, read on 2026-12-22, dates its boot to 18:10, so it
  lost power or rebooted.

Neither class explains the failing bulb commands, which began a day before the 2026-12-16 event.
[Why commands to the bedroom bulbs fail](zigbee2mqtt-bulb-routes.md) has that evidence.
