---
generated_from: scripts/docs/reference/hosts.py
generated_at: 2026-12-26 23:28 UTC
generated_sha: b8aa4d86c
---

??? note "Generated page: how to change it"
    This page is rendered from this repository by `scripts/docs/reference/hosts.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# All Hosts

4 host(s) in `hosts/`.


## daniel-box

k3s server / control-plane node. The host-package builder, the docs build, landings and most workloads run here.

| Fact | Value |
|---|---|
| LAN address | `10.0.0.215` |
| Host package | `homelab-daniel-box` (51 components) |
| Services declared | 75 |

## daniel-pi

Raspberry Pi. Runs no containers: the backup WireGuard VPN, the power-wake timer and the edge probe are host services.

| Fact | Value |
|---|---|
| LAN address | `10.0.0.139` |
| Host package | `homelab-daniel-pi` (20 components) |
| Services declared | 0 |

## daniel-pi5

k3s agent node, a Raspberry Pi 5 on an SD card. It is tainted, so only a workload that tolerates the taint runs here.

| Fact | Value |
|---|---|
| LAN address | `10.0.0.131` |
| Host package | `homelab-daniel-pi5` (17 components) |
| Services declared | 0 |

## daniel-server

k3s agent node. LVM storage and the UPS hardware behind the NUT shutdown chain.

| Fact | Value |
|---|---|
| LAN address | `10.0.0.161` |
| Host package | `homelab-daniel-server` (37 components) |
| Services declared | 0 |
