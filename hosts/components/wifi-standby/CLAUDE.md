# `hosts/components/wifi-standby`

A k3s node has a wired link and a WiFi link on the same LAN. This component keeps the WiFi link
silent while the wire has carrier, and lets it carry every address of the node when the cable
drops. `docs/hosts/k3s-node-plane-crons-and-incidents.md`, *Both nodes fall back to WiFi when
ethernet loses carrier*, has the fault it fixes and the live checks.

`k3s_node_wifi_standby_address` in a host's `vars.yml` is the switch, and it is empty by default
(`hosts/lib/tests/components/test_wifi_standby_component.py::test_an_empty_switch_ships_nothing`).

## The kernel moves the addresses, not the timer

Nothing here has to run at the moment the cable drops. Four settings make the kernel do it:

- **`arp_filter=1` on the WiFi link.** The kernel answers an ARP request there only if its route
  back to the asker leaves by WiFi. While the wire has carrier, that route leaves by the wire.
- **`ignore_routes_with_linkdown=1` on the wired link**, from the address pin. It takes the wired
  routes out of use when carrier drops, so the route back leaves by WiFi and the kernel answers.
- **A static address and stated routes on the WiFi link**, from
  `hosts/components/k3s-node/templates/netplan-wifi-fallback.json.j2`. That template says why a
  DHCP lease breaks this.
- **The MetalLB addresses are local routes on the announcing node.** MetalLB's speaker answers ARP
  itself, on every link, so `k8s/roles/metallb/builder.py:l2_advertisement` keeps it to the wired
  link. The kernel answers on WiFi, because an address with a local route is one of its own.

A device that probes for a free address, with sender `0.0.0.0`, still gets an answer from both
links. The kernel answers such a probe before it reads `arp_filter`, and the answer enters no ARP
table.

## Autonomous-role contract (the timer writes routes with no human in the loop)

- **Scope / exclusions:** one pass a minute. It writes local routes for the MetalLB addresses, with
  route protocol 186, on the announcing node only, and deletes one whose address left the list. It
  broadcasts one gratuitous ARP per address, none while the kernel routes by the wrong link, and
  writes the `wifi-standby` textfile. It changes no link, address, sysctl or main-table route.
- **Mode (explicit and reversible):** `k3s_node_wifi_standby_address` arms it. Emptying it drops the
  files, and the live sysctl key and local routes last until the next boot. The other nodes' ufw
  rules for the address go with it, two per reconcile run.
- **Authoritative sources:** the kernel's own route lookup for which link is in use, and the
  router's ARP reply over WiFi for whether that link works.
- **Abort valves:** none needed. Each write is one the kernel already holds, and a pass that never
  runs makes a move slower, not impossible.
- **Required evidence, every run:** the `wifi-standby` textfile. `CheckFailed` and
  `CheckNotReporting` read it, so a WiFi link that could not take over shows before an outage.
- **Next-run review:** read `journalctl -t wifi-standby` on the node. Each line names one thing that
  would keep the WiFi link from being silent, or from taking over.

ENFORCED: hosts/components/wifi-standby/tests/test_wifi_standby.py, hosts/lib/tests/components/test_wifi_standby_component.py.

## The gratuitous ARP shortens a move from about 40 seconds

A device keeps the hardware address it learned until its own ARP entry expires. In the VM test a
client took up to 38 seconds to reconnect after a pull, and none after one announcement. A
connection that stays busy can keep the wrong entry alive after the cable returns, and the
announcement ends that too.
