# Pi-hole DNS

Two Pi-hole instances run in the cluster so that a deploy does not take LAN DNS down. They roll one
at a time: instance 2 changes only after instance 1 is Ready, so one of them serves DNS throughout.
`k8s/roles/pihole/CLAUDE.md` holds the rules for editing the role.

## Unblock a site or add a name

**A site does not open because Pi-hole blocks it.** Allow its name on both instances. Run these on
daniel-box:

```bash
sudo k3s kubectl -n homelab exec deploy/pihole -c pihole -- pihole allow <name>
sudo k3s kubectl -n homelab exec deploy/pihole-2 -c pihole -- pihole allow <name>
```

Each instance keeps its own list. Nothing copies an entry to the other one and nothing backs it up, so
an instance that starts on an empty volume has lost it.

**A device needs a name.** Every name under `.local.<domain>` already resolves to Traefik. For any other
name, add a `host-record=` line to `k8s/roles/pihole/templates/config/pihole-dnsmasq.conf.j2`. Both
instances take it with the deploy.

## How the roll is ordered

Instance 1 renders into the `pihole` Kustomization and instance 2 into `pihole-deferred`. The
renderer makes `pihole-deferred` depend on `pihole`
(`scripts/renderer/renderer_lib/ordering.py`), and `wait: true` holds it until instance 1 is Ready.

A guard Job also protects the other direction. Before instance 1 rolls,
`k8s/roles/pihole/files/pihole_sibling_guard.py` checks that instance 2 has a ready endpoint. If it
has none for 300 s, the Job fails and Flux holds `pihole`, so instance 1 keeps serving.

## When the guard holds a deploy

A failed guard holds `pihole-deferred` too, so a fix for instance 2 in the same revision cannot reach
it. Deleting the failed Job does not help, because Flux recreates it under the same name.

To get past it:

1. Set `pihole_k8s_sibling_guard: false` in `k8s/roles/pihole/defaults/main.yml`, and merge that.
1. Wait for the revision to reach instance 2 and for instance 2 to be Ready.
1. Set it back to `true` in a second PR.

## Why it works this way

- **2026-09-28.** An image bump changed both pods in the same second, and Kubernetes recreated both.
  LAN DNS was down for 52 s, and both new pods failed their image pull against the resolver they
  replaced.
