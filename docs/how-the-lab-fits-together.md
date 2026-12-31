# How the Lab Fits Together

Four machines run the homelab, and one git repository describes all of them. A change merged to
that repository reaches the machines by itself. This page is the short tour. Each section links the
page that has the detail.

## The machines

- **daniel-box** runs the k3s cluster's control plane, the front door for web traffic, Jellyfin, and
  about half of the other services.
- **daniel-server** is a cluster node that runs the other half. The battery backup is plugged into
  it, and both servers shut themselves down cleanly when the power stays off. The two Raspberry Pis
  do not.
- **daniel-pi5** is a cluster node that takes only the pods made for it.
- **daniel-pi0** is outside the cluster. It holds the backup VPN, so remote access still works when the
  cluster is down.

[All Hosts](reference/hosts.md) and [All Services](reference/services.md) list what runs where.

## How a web request arrives

1. Pi-hole answers the name lookup at home, and Cloudflare answers it from outside.
2. Traefik receives the request and picks the service.
3. CrowdSec refuses an address it has banned.
4. Authelia asks for a login, unless the service records a reason not to.

[Traefik Plugins and Startup](edge/traefik-plugins-and-startup.md),
[CrowdSec Firewall](edge/crowdsec-waf-record.md) and
[Authelia Sessions and Second Factors](edge/authelia-sessions-and-crowdsec-init.md) cover the steps.
[Networking](reference/networking.md) lists every web address, and
[Private Access with WireGuard](edge/wireguard-private-homelab-access.md#addresses-and-settings)
lists the LAN addresses.

## How a change reaches the cluster

1. A pull request merges after its checks pass.
2. The `promote` workflow writes out every Kubernetes manifest, publishes them as one bundle and
   marks it as the one to run.
3. Flux applies it, removes what the bundle no longer holds, and waits for the pods to be healthy.

Nothing else deploys a service. When a change fails its checks, `promote` stops all deploys and puts
the last good bundle back, unless older software could damage a service's data. A change that passed
is undone by a pull request that reverts it. The `DEPLOY_HOLD` setting stops every promotion.
[Deploying a Change](deploy/deploying.md) has the steps and
[How Flux Deploys](deploy/flux-deploy-plane.md) has the detail.

## How a change reaches a machine

daniel-box builds one signed Debian package for each machine, `homelab-<hostname>`, from a commit
whose checks passed. Each machine installs its own package. The package carries the machine's
settings, scheduled jobs and system services, and a file that leaves the package leaves the machine.
[Host Packages](deploy/host-packages.md) has the steps, and its
[Adding a host](deploy/host-packages.md#adding-a-host) covers a new machine.

## Where the data lives

Longhorn keeps each volume on two machines at once, so one can stop without losing it. The volumes
that would hurt most to lose, such as the login service's data and Home Assistant, are copied to
Cloudflare R2 each day. Others that cannot be rebuilt are copied to Backblaze B2 each week. About
half of all volumes can be rebuilt and have no backup. The films, series and music are on one disk in
daniel-box, with no second copy and no backup.
[Longhorn Backup Tiers](adr/background/longhorn-backup-tiering.md) says which volume gets which, and
[Longhorn Disaster Recovery](recovery/longhorn-disaster-recovery.md) says how to restore.

Passwords and keys sit in the same repository, encrypted. Each is in a file of its own that the
machines using it can decrypt. daniel-box's operator key and an off-site recovery key can decrypt all
of them. [Secret Rotation](deploy/secret-rotation.md) says how to change one.

## How you hear about a problem

Prometheus and Loki collect measurements and logs, and Alertmanager sends the alerts to Discord. A
critical alert goes to email as well. If the whole lab goes quiet, Healthchecks.io notices from
outside and sends the alert instead.
[Alert Runbooks](monitoring/alerting/alert-runbooks.md) says what to do for most critical alerts,
and the link in each of the others opens its own page.
[Break Glass](recovery/break-glass.md) covers losing a machine.

## Why it works this way

The deploy path, the alerts and the machines' packages took this form between 2026-10-11 and
2026-11-12, when each replaced an older tool.
[Flux Deploys the Cluster](adr/0020-flux-applies-the-cluster-from-a-promoted-artifact.md),
[One Alert System](adr/0026-one-alert-plane-on-prometheus-and-alertmanager.md) and
[Each Host Has Its Own Package](adr/0029-each-host-is-configured-by-its-own-package-not-ansible.md)
give the reasons. [The archive](archive/README.md#plans-that-left-the-tree) says how to find the plans.
