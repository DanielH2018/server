# `hosts/components/k3s-overlay-guard`

The pod range and the Service range exist only inside the cluster. This component drops a packet
for either one that arrives on a node's wired or WiFi link. Nothing legitimate sends one: the
nodes' own pod traffic enters on `flannel.1`, and a LAN client uses a MetalLB address, a hostPort
or a node address.

## A load that cuts off a node takes itself out

`files/k3s-overlay-guard` pings each other node's overlay address before and after it loads the
ruleset. When one stops answering and comes back without the ruleset, the script leaves the table
deleted and exits 1. It then refuses that same ruleset at every later start, so a reboot does not
bring the fault back. A changed ruleset is tried again
(`hosts/components/k3s-overlay-guard/tests/test_k3s_overlay_guard.py::test_a_ruleset_that_cuts_off_a_node_is_removed_and_refused_until_it_changes`).
At boot the unit may run before `flannel.1` exists. It then loads the ruleset with nothing to check.

## Ways out

- **In git:** set `k3s_overlay_guard_enabled: false` in the host's `vars.yml`. The package then
  ships a ruleset that deletes the table, and reconcile restarts the unit. Dropping the component
  from `package.yml` leaves the table loaded until the next boot.
- **By hand, at once (operator-only):** `sudo nft delete table ip k3s_overlay_guard`. The next
  boot or package change loads it again.

`rootq nft` prints the table on daniel-box and daniel-server, with its name masked: look for the
chain with `priority raw` near the end. The counter holds the packets dropped since the last load.
`journalctl -u homelab-k3s-overlay-guard` names the nodes that still answered after the load.
