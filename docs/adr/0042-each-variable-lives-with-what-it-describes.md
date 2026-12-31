---
id: "0042"
title: Variables Live with What They Describe
status: Accepted
date: 2026-11-25
governs: []
---

# Variables Live with What They Describe

Each variable lives in the tree of the thing it describes: `estate/`, `k8s/`, `hosts/` or one host's
folder. The `inventory/` folder is gone. This is in force today. `estate/CLAUDE.md` says which file
a variable goes in.

## Status

Accepted on 2026-11-25. It replaces the `inventory/` folder that [The Ansible Folder Is
Renamed](0030-the-ansible-tree-is-renamed-for-what-it-holds.md) named.

## What changed since

- 2026-12-25: `docker_engine_packages` and `compose_services` left with Docker.

## Context

`inventory/` kept Ansible's layout: `group_vars/all.yml` for every host and one
`host_vars/<host>.yml` each. Ansible is gone ([Each Host Has Its Own
Package](0029-each-host-is-configured-by-its-own-package-not-ansible.md)), and the layout had three
costs.

- **A host was described in two trees.** `hosts/daniel-box/package.yml` said what the host runs, and
  `inventory/host_vars/daniel-box.yml` said with which values.
- **The host list had two sources.** Some tools listed `host_vars/*.yml`, and others matched
  `hosts/*/package.yml`.
- **Every k8s role rendered with daniel-box's values merged in.** A role read a daniel-box value by
  bare name, and nothing at the read said so.

A test render on 2026-11-25 without daniel-box's values found that only three keys mattered. Two of
them, `claude_code_triage_enabled` and `k3s_agent_node_ips`, dropped a volume or a Job with no
error. No `inventory/` key repeated a role or component default, and no host key overrode a k8s role
default.

## Decision

`inventory/` is deleted. Each value lives in the tree of the thing it describes.

```
estate/vars.yml           facts about the whole estate: domain, tz, lan_subnet
k8s/vars.yml              facts about the cluster: k3s_pod_cidr, VIPs, k8s_namespace
hosts/vars.yml            defaults every host shares: has_*, docker_engine_packages
hosts/<host>/package.yml  what the host runs
hosts/<host>/vars.yml     its values, compose_services included
```

The layers, weakest first:

```
host render:     component defaults < estate < k8s < hosts < hosts/<host>
package render:  component defaults < estate < k8s < hosts
k8s render:      role defaults      < estate < k8s
```

- **Subject decides the file, not reader.** A host component that reads `k3s_pod_cidr` does not move
  it. `hosts/vars.yml` is the exception that visibility forces: a k8s render cannot read it, so a
  host-plane value that a k8s role reads, such as `weekly_reboot_hour`, is an estate value.
- **A k8s role names the host it reads from.** It writes `hosts[k8s_primary_node].render_gid`.
- **A shared key has one file.** A key is declared in only one of `estate/vars.yml`, `k8s/vars.yml`
  and `hosts/vars.yml`, and it does not repeat a role or component default.
  `scripts/lib/estate.py:Inventory.shared_layer` refuses a key declared in two shared files.
- **A host file may add or override, within bounds.** It may declare a new key, or override a
  `hosts/vars.yml` key or a component default. It never repeats an estate or k8s key.
- **A host is a directory holding `package.yml`.** The host list derives from that alone.
- **`lib.estate` is the only checkout module that knows these paths.**

The k8s file sits beside the service list in `k8s/`.

## What was rejected

- **Moving all of `inventory/` into `hosts/`.** 43 of its 86 shared keys described the cluster. They
  would sit in a directory named for hosts.
- **Moving only `host_vars`.** It fixes the first two costs and leaves one half-empty directory for
  the shared file.
- **Placing each key by who reads it.** 41 of the 86 keys were named in both `hosts/` and `k8s/`,
  and adding a reader would move a key.
- **A root `estate.yml`.** homelab-mcp mounts checkout directories from its node. A single-file
  mount holds the old inode after git replaces the file, so the pod would serve stale content.
- **A separate `hosts/daniel-pi0/services.yml`.** `compose_services` is a host value that
  `hosts['daniel-pi0']` already carries to the k8s templates. A second file adds a layer for one key.

## Consequences

- Three gates matched `inventory/` by path and would have stopped matching with no error: the
  Renovate agent's landing refusal, the approval check on a landing, and the pin scan in
  `scripts/validate/cluster_pins.py`. A later move has the same trap.
- A `renovate.json` entry that names a moved file stops bumping its pin and reports nothing.
- A key that one plane reads can be promoted to the estate only by moving it, so `git log` on the
  key crosses a file.
- Reversing this means a second migration of the same size.

## Rulings

The operator ruled on 2026-11-25:

1. **The directory is named `estate/`.** It matches `lib/estate.py`.
2. **`k3s_agent_node_ips` moves to `k8s/vars.yml`.** Its value is Jinja that reads
   `hosts['daniel-server']`. `render_context` passes no Jinja value through `hosts`, so a role
   cannot read it from daniel-box's file. The key describes the cluster.
3. **A Renovate PR that changes `k8s/vars.yml` is refused.** The file holds `crowdsec_k8s_image`,
   and `inventory/` had the same refusal.
4. **homelab-mcp serves `estate/` and stops serving host values.** Serving them means serving
   `hosts/`, which is a wider read than `inventory/` was.

## Governs

No line carries a marker for this record.
