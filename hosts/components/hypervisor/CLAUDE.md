# `hosts/components/hypervisor` — KVM/libvirt on daniel-server

Makes daniel-server able to run VMs. What it runs is the monthly etcd restore drill's two
throwaway guests, plus the network and egress fence they attach to.

This file holds the rules.
`hosts/components/hypervisor/docs/hypervisor-libvirt-internals.md` holds the working-out behind
them — the staging reap, the subnet census, the inert UFW attempt, the fence's tiles, the UUID
collisions, what ships into the drill guest, and why nothing in the cluster reads this drill's
local stamp.

- **Host:** `homelab-daniel-server` alone lists this component, and no inventory flag gates
  it.
- **What a package cannot ship, `etcd-drill-prepare` makes before each run:** the checksum-pinned
  base image, the guest's pinned host key, the seed ISO that embeds its private half, and the
  stamp and log directories. Its failure fails the run, and the rule on the drill's textfile
  pages when the next verdict is overdue.
- **The drill runs as root, and a person runs `virsh` here with `sudo`.** No homelab package adds
  the operator to a virtualisation group
  (`hosts/lib/tests/package_builder/test_host_package_tmpfiles_users.py::test_no_package_joins_the_operator_to_a_host_management_group`).
  libvirt's own install script adds every sudo user to `libvirt` at each upgrade, so
  `hosts/components/hypervisor/files/libvirtd-socket.conf` gives the read-write socket to root.
- **libvirt's `default` network stays off:** a third firewall-state writer beside flannel and
  kube-router otherwise. Reconcile removes its autostart link, and `etcd-drill-prepare`
  stops it. The libvirt arm never touches an object it did not declare.
- **To take it away:** drop the component from `hosts/daniel-server/package.yml`. The arm undefines
  the network and the filter it recorded, and the timer stops. The packages and `/var/lib/libvirt`
  stay, because a disk image is not reversible the way a package is.

## The staging network

`component.yml` declares one NAT network, `staging`, on `virbr-stage`, subnet
`192.168.140.0/24`, to reconcile's libvirt arm. The arm defines it from the packaged XML under
`/usr/lib/homelab/libvirt/`, never into libvirt's own store, and keeps it started and autostarted.

The drill guest's address is the network's one **DHCP reservation**, on a fixed MAC outside the
dynamic range. **The domain's interface MAC must equal that reservation**: drift leaves the
guest booting on a dynamic address the orchestrator never gets an answer from.

The agent guest, `etcd-drill-agent`, has no reservation. It takes a dynamic lease, and the
orchestrator reads its address with `virsh domifaddr --source lease`. Adding a reservation
instead would need a live `net-update` by hand, because the arm's define reaches only the
persistent config.

ENFORCED by `tests/staging/test_staging_network.py` — nothing else in the repo
validates libvirt XML.

## The egress fence is an nwfilter

`component.yml` declares a libvirt nwfilter, `staging-egress-fence`, dropping guest traffic to
`lan_subnet`, `k3s_pod_cidr` or `k3s_service_cidr`; the domain's `<interface>` references it by
name. Without it the guest reaches production masqueraded as daniel-server.

**A UFW `route deny` is inert here**: libvirt's own FORWARD accept is reached first. The docs
page has why.

Three mechanics decide whether a change lands:

- **A filter applies when the interface is CREATED**, so a `<filterref>` added to a domain
  template leaves a running guest unfenced. Both drill guests are transient and always start
  fenced.
- **The CIDR drops assume no pod network between the guests.** The drill guest's scratch server
  runs `--disable-agent` and the cluster runs `--flannel-backend=none`, so no pod traffic
  crosses the tap device. Turning flannel on would put it there, where the pod-CIDR drop breaks
  it. `tests/staging/test_staging_egress_fence.py` fails when either flag leaves the drill
  script.
- **Editing a rule inside the filter needs no restart**, because the template pins the filter's
  UUID. `net-define` collides the same way, so `hypervisor_staging_net_uuid` pins the live
  network's. The arm's define reaches only the persistent config, so a changed DHCP
  reservation also needs a live update by hand;
  `hosts/components/hypervisor/docs/hypervisor-libvirt-internals.md` has why.
- **A referenced filter cannot be undefined** while a guest holds it. `virsh destroy` that
  domain first, then undefine, and the next reconcile defines it again.

### Whether it fires is measured during a drill

`fence_check` in the orchestrator dials every fenced range plus an internet control target from
inside each guest, **before either guest is handed the cluster token or the R2 credentials**. A
leak from either aborts the run with nothing staged, and the leg writes one verdict for both.

- **The control target is load-bearing**: the two cluster targets (the `kubernetes` Service, a
  pod IP) carry a host-side control leg, and a refusal from BOTH sides means the target moved or
  a NetworkPolicy refuses daniel-server too. A Service-CIDR target must be one daniel-server
  reaches, per `hosts/components/hypervisor/defaults/main.yml:DECIDED: the kubernetes Service`.
- **The pod target is the first `cni0` neighbour daniel-server pings**, because a STALE entry can
  name a finished Job's pod.
- **An unproven target does not fail the drill**, per the `# DECIDED: a leak aborts` marker. It
  alarms on the fence's OWN check, `etcd-restore-drill-egress-fence`: the drill's verdict reads
  `up` through an unproven range.

ENFORCED by `tests/staging/test_staging_egress_fence.py`, which holds the filter's
shape, and by `tests/staging/test_staging_egress_fence_fires.py`, which runs the leg
against stub dials — one test per verdict.

## Autonomous-role contract (the monthly drill creates and destroys a guest)

One timer here changes state: `homelab-etcd-restore-drill.timer`, the monthly root job that runs
the FULL etcd restore drill (`docs/recovery/k3s-etcd-restore.md` says what it proves) in the
guests this host builds. `etcd-drill-prepare` prepares the drill guest, `etcd-drill`, whose
seed the agent guest `etcd-drill-agent` shares. Both are **transient, never defined**, so no
restored etcd database, token copy or R2 credential outlives a run. Their host key is pinned,
not accepted on first connect.

- **Scope / exclusions:** `virsh create` both guests from disks converted from the base image,
  run `scripts/backup/etcd_restore_drill.sh` in the drill guest against the newest off-box
  snapshot in R2, and join the agent guest to its scratch server under a node name the snapshot
  does not hold. Then `virsh destroy` both guests and delete the disks. **Never** `virsh
  define`, never the live cluster, and never the name `daniel-server` for the agent: its
  kubelet would start every restored pod bound there, with real credentials.
- **Mode (explicit + reversible):** `hypervisor_etcd_drill_armed` (`defaults/main.yml`, `true`)
  gates the timer's enable link; `false` stops it at the next package version. The
  `etcd-restore-drill-vm` entry in `component.yml` holds the cadence and both verdicts' deadline.
- **Authoritative sources:** the snapshot listed in R2, daniel-server's own
  `/usr/local/bin/k3s`, and `K3S_TOKEN` from the k3s-agent unit's env file — a wrong token fails
  the restore loudly. Nothing rewrites that file on a joined agent, so after a deliberate
  server-token rotation the drill fails until the operator updates it.
- **Abort valves:** a failed drill runs once more a minute later, and only the second one reports;
  teardown on every exit path of a run that holds the drill's lock; the pinned guest host key; the deadline pinned
  between one timer period and two; the egress-fence leg, which aborts before any credential is
  staged.
- **Required evidence:** `/var/log/etcd-restore-drill/<run-id>/` — including
  `egress-fence.log`, the fence leg's per-target verdicts from each guest, and `agent.log`, the
  agent guest's k3s journal — retained
  `hypervisor_etcd_drill_log_retention_days`, and the two textfile verdicts that alarm,
  `etcd-restore-drill-vm.prom` (the drill) and `etcd-restore-drill-egress-fence.prom` (the fence
  leg) in node_exporter's textfile directory, with one deadline. `CheckFailed` and
  `CheckNotReporting` read them, and the run's
  `status=` and `fence=` syslog lines carry the messages.
- **Next-run review:** read the last run's directory before changing the cadence or what ships
  into the guest. `tests/staging/test_staging_egress_fence.py` pins the fence, and
  `tests/staging/test_etcd_drill_vm.py` pins the host key, no
  `define` and the deadline.
