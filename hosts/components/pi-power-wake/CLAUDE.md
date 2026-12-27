# `hosts/components/pi-power-wake`

The UPS chain powers daniel-box and daniel-server off during an outage. When mains returns before
their UPS battery is empty, their outlets never lose power, so their firmware does not start them
again. This timer on daniel-pi0 wakes them over the LAN.

## Autonomous-role contract (the timer powers a node on with no human in the loop)

- **Scope / exclusions:** one ping a minute to the signal device, pings to the two nodes during an
  outage, and a Wake-on-LAN broadcast to a node that an outage took down. It powers nothing off,
  sends nothing to a UPS, and never wakes the Pi itself or any third host. It writes only
  /var/lib/pi-power-wake/, /run/pi-power-wake/ and pi-power-wake.prom in node_exporter's textfile
  directory.
- **Mode (explicit and reversible):** `/usr/lib/homelab/pi-power-wake hold` on the Pi stops all
  waking, `release` allows it again and `status` shows it. The hold is the file
  /var/lib/pi-power-wake/do-not-wake, so it survives a reboot and a package install. Dropping the
  timer's enable link from a package version disarms the component for good.
- **When it wakes a node:** all of these hold.
    1. The signal went silent, and the node went down 4 to 30 minutes later. The node must
       answer on the fourth tick of the silence. The UPS shutdown comes 480 s after mains fails.
    2. The signal has answered for 5 minutes without a gap.
    3. No hold is set.
    4. This outage has had fewer than two wakes of the node, and the last was 10 minutes ago. A
       wake whose packet could not be sent counts as one.
- **Authoritative sources:** the signal device's answer to a ping, and the outage record the Pi
  keeps for each node. A silence that no tick saw begin starts no outage, because its age is
  unknown. That covers a first run, a reboot of the Pi and a gap of more than 3 minutes.
- **Abort valves:** a record that is missing, malformed or more than a day old wakes nothing. The
  script counts a wake in the record before it sends the packet, and sends nothing when that write
  fails. It waits for NTP before a wake, because the board has no battery clock and cannot
  otherwise tell the record's age. The record closes once the node has been up for 15 minutes, so
  a later planned power-off is not woken.
- **Required evidence, every cycle:** pi-power-wake.prom, every 5 minutes and on each change. It
  holds the hold's start, the last wake and whether an address is known for each node, and whether
  the signal answered. Its check fails while the Pi cannot do its job: no address for a node, a
  wake that was not sent, a node still down after two wakes, or a signal silent for a day. A
  recorded outage, a wake and a refused wake are each one warning line in the journal, which
  homelab-pi-journal-warnings ships to Loki.
- **Next-run review:** after an outage, read `pi-power-wake status` on the Pi and the
  `pi-power-wake` lines in the journal before you change a threshold. `CheckFailed` and
  `CheckNotReporting` for check `pi-power-wake`, and `PiPowerWakeHeld`, are the three alerts.

ENFORCED: hosts/components/pi-power-wake/tests/test_pi_power_wake.py, which runs the script tick
by tick, and hosts/lib/tests/components/test_pi_power_wake_component.py, which renders the package.

## A planned power-off can look like an outage

The script reads only the order of two silences. A signal device that drops off the LAN for any
other reason, followed by a planned power-off 4 to 30 minutes later, reads as an outage. That ends
once the signal has answered for 5 minutes and the node still answers, because a UPS shutdown takes
less time. Set the hold before you power a node off.

## The Pi keeps every hardware address it sees for a node

A node's Wi-Fi card can answer ARP for the node's one address: always on a node without
`k3s_node_wifi_standby_address`, and while the cable is out on a node with it. The Pi's neighbour
table then holds the Wi-Fi card, and a packet to that card wakes nothing. So the record keeps the last four addresses, and a wake sends one packet to each. No
metric, log line or commit carries an address, because this repo is public. To check that the
wired card is among them, compare the `macs=` field of
/var/lib/pi-power-wake/daniel-box.state on the Pi with
`cat /sys/class/net/eno1/address` on daniel-box. daniel-server's wired card is `enp88s0`.

## The signal device must have no battery

`hosts/components/pi-power-wake/component.yml:defaults.pi_power_wake_signal_ip` names it. A device on a UPS
never goes silent, and one whose address moves reads as a permanent outage. After a day with no
answer the check fails, because an outage cannot be seen without the signal.
