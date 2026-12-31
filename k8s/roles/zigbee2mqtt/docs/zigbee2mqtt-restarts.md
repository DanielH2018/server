# Why Zigbee2MQTT Restarts

Zigbee2MQTT (Z2M) talks to the SLZB, the Zigbee coordinator, over the network. It exits when it
loses the coordinator or cannot reach the MQTT broker at start. This page says how to tell the three
causes apart from the log. Loki lines carry pod-local time from the `TZ` env, and alerts are UTC.
`k8s/roles/zigbee2mqtt/CLAUDE.md` holds the rules for editing the role.

## Read the log to find the cause

| The log says | Cause | What to do |
|---|---|---|
| `Port Error: read ECONNRESET`, `Adapter disconnected` | The coordinator socket reset | Nothing |
| `read ETIMEDOUT`, then `connect EHOSTUNREACH` | The coordinator is off the network | Check its power and switch port |
| `MQTT failed to connect` (`ECONNREFUSED` or `connack timeout`) | The broker was not ready at start | Check mosquitto |

- **Coordinator socket reset.** The SLZB drops the link, Z2M exits with code 2, and the next start
  connects within 2 s. The device stays up. `Z2M_WATCHDOG` in
  `k8s/roles/zigbee2mqtt/builder.py` restarts Z2M inside the container, so these do not count as
  container restarts.
- **Coordinator off the network.** This lasts for minutes and leads to a crash loop. The fix is on
  the device side. The SLZB's own page (`http://<slzb_ip>/`) shows its uptime, and so whether it
  lost power or rebooted. The page needs its login, which only the operator has. `ExtraProbeFailed`
  warns on Discord after about 17 minutes.
- **Broker not ready at first start.** It happens right after a node event. The watchdog starts only
  after a successful first start, so the `mqtt-broker-wait` init container covers this. It sends
  mosquitto an anonymous MQTT CONNECT and starts Z2M only when a CONNACK comes back. A plain TCP
  wait would miss the `connack timeout` case, where the port accepts before the broker answers.
  mosquitto refuses the anonymous login, and that refusal is the CONNACK, so the pod holds no
  credential. After 180 s the init container fails, and the pod shows `Init:CrashLoopBackOff`.

Neither coordinator cause explains the failing bulb commands. They began on 2026-12-15, a day before
the 2026-12-16 outage. [Why Bedroom Bulb Commands Fail](zigbee2mqtt-bulb-routes.md) has that
evidence.

## Why it works this way

- **2026-10-15 to 2026-11-14.** There were 8 socket resets and 6 broker waits. The coordinator was
  off the network for 11 to 42 minutes on 2026-10-18, 2026-10-27 (twice) and 2026-11-11, and those
  loops made most of the restart count. On 2026-11-11 the SLZB's `uptime` reset.
- **2026-12-05 14:18 and 2026-12-18 23:36 UTC.** Socket resets. Z2M was back within 5 s, and the
  SLZB did not reboot at the second.
- **2026-12-16 18:01 UTC.** The coordinator was off the network until 18:13. Its `uptime` dates its
  boot to 18:10, so it lost power or rebooted.
- **2026-12-26 21:45 UTC.** The coordinator was off the network until 21:51, and Z2M was back at 21:53.
  The operator had unplugged it by accident.
