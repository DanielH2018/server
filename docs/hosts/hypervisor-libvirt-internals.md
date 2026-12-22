# hypervisor internals — the retired staging guest, the network and the fence

Working-out moved off `hosts/components/hypervisor/CLAUDE.md` (#2991), which a session reads
on every touch of the component. That doc keeps the rules; this page keeps how each one was
arrived at. `docs/archive/staging-cluster.md` is the record of the cluster this host once
carried, and `docs/recovery/k3s-etcd-restore.md` is the drill the surviving guest runs.

## The retired staging guest, and the key withdrawal that stays

**HISTORY — the staging guest.** `daniel-stage` (8 GiB, 4 vCPU, a 100 GB qcow2) was removed on 2026-09-29 (#2941), after the operator ended manual staging sessions and the GitOps tick stopped consulting it (#2859). `teardown.yml` runs only when `has_hypervisor` goes false, and that flag stays true on daniel-server for the drill, so deleting `guest.yml` alone would have left the domain running as an unmanaged orphan. A reap on the install path destroyed the domain, undefined its storage and removed the staging gate's files, and `gitops_deploy`'s `retired.yml` did the same on daniel-box for the staging-backfill units. Both reapers were deleted once the hosts converged (#3272); the repo history of `reap_staging.yml` holds the first.

**HISTORY — the withdrawal of the gate's key.** The role took each retired public half out of
`authorized_keys` on every apply, on every host, until H7.34 emptied it. The private half
(`staging_gate_ssh_key`) is out of SOPS and out of the rotation registry.

## Why the staging subnet is `192.168.140.0/24`

The number was chosen against a census of what daniel-server actually routes: `10.0.0.0/24`
(LAN), `10.42.0.0/16` and `10.43.0.0/16` (k3s), `10.200.0.0/16` and `172.17.0.0/16` (bridges
the retired Docker install left behind), and `192.168.122.0/24` (libvirt's `default`). Being
outside `10/8` means a future k3s or Docker range cannot grow into it.

The package installs the network XML under `/usr/lib/homelab/libvirt/`, and the libvirt
arm of reconcile defines from there. libvirt's own `/etc/libvirt/qemu/networks` is its internal store, written
by `net-define` and not meant to be edited underneath it. The define runs only when the packaged
file's hash changes or the network is undefined.

The network keeps the name `staging` after the cluster went. daniel-server's copy carries that
name under a UUID libvirt refuses to redefine under another one, so renaming it would mean
destroying and rebuilding the bridge for cosmetics.

`tests/staging/test_staging_network.py` renders the template and parses it. That matters
more here than elsewhere: nothing else in the repo validates libvirt XML, and two bugs in this
role reached a real host in one afternoon because every check only parsed the file it lived in.

## The UFW route deny was inert, and why

The first fix for the guest reaching the production LAN was a UFW `route deny` on this host. It
deployed, `ufw status` listed it, and the probe still reached all three targets.
`/etc/default/ufw` already carried `DEFAULT_FORWARD_POLICY="DROP"`, so if UFW's forward chain
governed this traffic the guest would have been fenced before that rule existed — libvirt's own
FORWARD accept is reached first. The fence that replaced it is the hypervisor component's nwfilter,
`hosts/components/hypervisor/templates/staging-nwfilter.xml.j2`.

The reachability that forced the fence was measured on 2026-08-27 from inside the guest, which
reached the whole production LAN masqueraded as daniel-server: MetalLB VIP 301, k3s API 401,
and daniel-pi's unauthenticated wg-easy admin UI 200.

**Whether the fence fires is measured during a drill.** That half used to be
`scripts/diagnostics/staging_egress_probe.py`, an on-demand probe inside the persistent
`daniel-stage` guest — the only place reachability can be measured from. It went with the guest
(#2941) and came back as a leg of the drill orchestrator (#2943), because the drill's guest is
transient: it exists only while a drill runs, so the measurement has to run during one.

`fence_check` in `etcd-restore-drill-vm.sh.j2` dials the three fenced ranges plus an internet
control target from the guest, after ssh comes up and before the guest is handed the cluster
token or the R2 credentials — so a leak aborts the run with nothing staged. The evidence is
`egress-fence.log` in the run's directory, and the verdict rides the run's `status=` syslog
line (`fence=hold`, or `fence=hold,unproven=<labels>` when a target answered from neither the guest
nor daniel-server, which means the target moved rather than that the fence held).

**The verdict also reports on a check of its own**, `etcd-restore-drill-egress-fence`, added
in #3021 as a Kuma tile and carried since M6 batch B4 by `EtcdRestoreDrillEgressFenceFailed`.
Riding the drill's own check gave the leg's two non-fatal outcomes no alarm at all. A
leak did alarm, but named the full drill — an operator reading that alert sees a
failed restore drill rather than a guest that reached production. An unproven target alarmed
nowhere: it leaves the drill PASSING, so its label sat in the message text of an `up` verdict
and one fenced range went unmeasured every month until someone read a green run. The leg exists so
that an unmeasured fence does not read as a held one, and at the monitor layer it still did.

- `report_fence` writes it from inside `fence_check`, BEFORE the two paths that call `fail` —
  a leak ends the run, so a report placed after the verdict would never happen. It logs a
  `fence=<status>` syslog line beside the textfile, which carries the message.
- `down` covers both a leak and an unproven range; `up` needs every fenced range dialled and
  refused with the internet control reachable. The message says which, and names the targets.
- A run that dies before the leg ever executes writes nothing here, and the verdict's deadline
  then expires on its own. That is the honest reading of a fence nobody measured this month.
- **Neither critical severity nor email**, unlike the drill's check, and those are one
  decision: critical is exactly the email tier here. The fatal half already escalates through
  the drill's check, so what is unique to this one is a probe whose target moved — a
  maintenance fault, not a page.
- Both drill push tokens, `etcd_drill_full_push_token` and `etcd_drill_fence_push_token`, stopped
  being read at M6 batch B4's Cutover-2, which retired their env file on daniel-server with an
  `absent` task. B4's token PR retired both keys a week later.

The two cluster targets carry a host-side control leg. Without it a probe against an address
that no longer answers would pass forever. The pod IP is discovered from `ip neigh show dev cni0`,
and the leg takes the first neighbour daniel-server pings, because a STALE entry can name a
finished Job's pod. The Service-CIDR target is the `kubernetes` Service at the first address of
`k3s_service_cidr`, which no NetworkPolicy reaches.

**HISTORY —** the Service-CIDR target was Longhorn's frontend ClusterIP until 2026-12-02. The
`longhorn-ui` NetworkPolicy of 2026-11-25 refused daniel-server as well, so the 2026-12-01 drill
reported that target unproven, beside a pod IP that belonged to a finished configarr Job.

## Why the drill guest always starts fenced

A libvirt nwfilter applies to an interface only when that interface is created. It never
re-applies to one already running, so a `<filterref>` added to a domain template would leave an
existing guest unfenced. The drill's guest gets a fresh tap device every run, so this guest
always starts fenced regardless.

## Two libvirt UUID collisions the templates pin around

- **A redefined nwfilter re-applies to every interface already referencing it**, so editing a
  rule inside the filter needs no guest restart. That works only because the template pins the
  filter's UUID: with no `<uuid>` libvirt mints one and then refuses the name collision, so the
  arm would define once and fail on every later change.
- **`net-define` collides the same way.** The first change to `staging-network.xml.j2` since
  bring-up — the drill guest's reservation, 2026-09-11 — failed with `network 'staging' already
  exists with uuid ...`. The network on daniel-server predates the pin and carries a random
  UUID, and libvirt refuses a same-name define under any other UUID even after `net-undefine`.
  So `hypervisor_staging_net_uuid` pins the value `net-uuid` read on 2026-11-07. A re-define
  still only rewrites the persistent config: the running `dnsmasq` keeps the reservations it
  started with, so a changed reservation also needs `net-update --live` by hand, rather than a
  restart of the network under whatever is on the bridge.
- **A referenced filter cannot be undefined.** `nwfilter-undefine` reports "Requested operation
  is not valid: nwfilter is in use" while a guest holds it, so clearing a stray one means
  `virsh destroy` on whatever domain holds it, then `virsh undefine`, and the next reconcile
  defines it again.
  The refusal is a feature: the fence cannot be removed out from under a running guest.

## How the drill guest is built and torn down

The package ships the domain XML and the cloud-init templates. `etcd-drill-prepare` runs before
each drill and makes the base image, the pinned host key and the seed ISO, because none of them
can ship in a package.
`etcd-restore-drill-vm`, the monthly root timer's job, converts a disk from the base image, `virsh
create`s the guest from that XML, runs the drill, then `virsh destroy`s the guest and deletes
the disk on every exit path. Nothing `virsh define`s it, which keeps any restored etcd database, token
copy or R2 credential from outliving a run.

The guest's host key is pinned rather than accepted on first connect. A fresh disk every run
means a guest-minted key every run, so the orchestrator would otherwise have to accept any key
— and anything else that ever lands on this bridge could then answer for the address. `etcd-drill-prepare`
generates the key, seeds it through cloud-init's `ssh_keys`, and the orchestrator connects
with `StrictHostKeyChecking=yes` against that one public half.

## What ships into the drill guest, and where each piece comes from

- daniel-server's own `/usr/local/bin/k3s` — the same version as the server that wrote the
  snapshot. The drill prints the snapshot's recorded node versions beside it.
- `K3S_TOKEN` from the k3s-agent unit's environment file. It is identical to the server's
  `token` when no `--agent-token` is set, and a wrong one fails the restore stage loudly. The
  k3s installer writes the file at the agent's first join, and nothing rewrites it:
  `hosts/bootstrap-host.sh` runs the installer only for a missing binary. A deliberate server-token
  rotation therefore makes the drill fail loudly until the operator updates the file.
- The R2 write credentials, which `homelab-secrets` renders to tmpfs behind
  `/etc/homelab/etcd-drill-s3.env`. That is a residency
  the drill added: those credentials sit on this host as well as on daniel-box.

`scripts/backup/etcd_restore_drill.sh` cannot pass beside a live k3s, so the guest is made to
look like a k3s server node whose k3s is stopped and the script runs there unmodified. What
persists after a run is `/var/log/etcd-restore-drill/<run-id>/` — drill stdout, `restore.log`,
`server.log`, `agent.log` and `egress-fence.log` — pruned at
`hypervisor_etcd_drill_log_retention_days`.

## The agent guest

A second transient guest, `etcd-drill-agent`, joins the drill guest's restored scratch server
as a k3s agent. It renders from the same domain macro, `templates/etcd-drill-domain.j2`, and
boots from the same seed, so it carries the same pinned host key. It differs in name, MAC and
disk.

- **Its address.** It has no DHCP reservation, so it takes a lease from the dynamic range. The
  orchestrator reads that lease with `virsh domifaddr --source lease`, then pins the host key
  at the address it found. A reservation would need a live `net-update` by hand, because the
  libvirt arm's define reaches only the persistent network config.
- **What ships into it.** daniel-server's `k3s` binary and `K3S_TOKEN`, written as
  `/etc/etcd-drill-agent.env` for `systemd-run`'s `EnvironmentFile`, so the token never sits
  in argv. It gets no R2 credential. The fence leg dials from it as well as from the drill
  guest before either is handed the token, because an agent holding the token could join
  production if the fence leaked.
- **What runs.** `k3s agent --server https://<drill guest>:<PORT> --node-name etcd-drill-agent
  --disable-apiserver-lb`, as the transient unit `etcd-drill-agent`. The port is the drill
  script's own `PORT`, read by sourcing it. `--disable-apiserver-lb` keeps the agent on the scratch server,
  because the restored `kubernetes` endpoints still name daniel-box.
- **What keeps restored workloads off it.** A kubelet runs every pod bound to its node. The
  node name is one the snapshot does not hold, and both k3s stages of the drill run with
  `--disable-scheduler`, so nothing new is bound. The drill fails if a restored pod is bound to
  the node anyway. A restored pod carries real credentials, and the guest has internet egress.
- **What it proves.** An agent holding the cluster token trusts the restored CA through the
  token's hash and gets its certificates from the restored server. It does not prove
  daniel-server's own rejoin under its node name and node password.

## The SUC rehearsal mode

`/usr/lib/homelab/etcd-restore-drill-vm --rehearse-suc` (H6.1b2), run after
`/usr/lib/homelab/etcd-drill-prepare` on a host that has not drilled yet, rehearses the `system-upgrade` Plan on this
guest before it touches production. It is run by hand and never scheduled. The H6 plan's
*Rehearsal in a drill guest* section owns the design. This section holds what the code does.

- **What runs.** The orchestrator builds the guest behind the same fence. It then ships a
  guest-side script and the rendered bundle, and installs k3s at `--guest-version` from the
  release installer checked against the pinned sha256. A registry pod on the node and Flux's
  `source-controller` and `kustomize-controller` follow. The guest downloads the pinned `flux` CLI, pushes the
  bundle to that registry, and applies an OCIRepository and the rendered Kustomization.
- **The overlay.** `files/suc_rehearsal.py` points the rehearsed Plan's `kubernetes.io/hostname`
  clause at the guest and drops `prepare`. It also drops the Kustomization's `dependsOn`,
  `postBuild` and `decryption`, which the guest cannot resolve. It refuses a Plan with no hostname
  clause, a Kustomization with no `healthCheckExprs`, and a placeholder left in the bundle, because
  each would let the run pass without exercising the Plan. The helper needs PyYAML, so the
  orchestrator runs it with `.venv/bin/python` under `--repo`. That environment exists once
  `uv run` has run in the checkout, which rendering the bundle does.
- **The verdict.** `--expect upgrade` passes when the node's `plan.upgrade.cattle.io/<plan>` label
  equals the Plan's `latestHash`, the kubelet reports the Plan's version, and the Kustomization
  reads Ready at the pushed revision. `--expect red` passes when that Kustomization is not Ready
  and the Plan's own `Complete` condition is `False` with reason `JobFailed`. A Kustomization that
  is red for another reason does not pass. The Kustomization's reason and message are written
  verbatim to `rehearsal-verdict.txt`, which H6.1c reads to pin the string.
- **What it leaves alone.** It stages no cluster token and no R2 credential. It writes no
  `last-success-full` stamp and no textfile verdict, so a rehearsal never stands in
  for the monthly drill. It takes the drill's lock, so the timer and a rehearsal cannot hold the
  guest together. It ignores `hypervisor_etcd_drill_armed`, which is the timer's switch.
- **Evidence.** The run directory under `/var/log/etcd-restore-drill/` also holds
  `rehearsal-snapshot.json` (the last read of the guest) and `rehearsal-state.txt` (the objects and
  the k3s log).
- **Not proven.** The guest has no Longhorn and one node. It proves the server Plan and the Flux
  apply, not the gates or the agent's wait.

## The bootstrap drill mode

`/usr/lib/homelab/etcd-restore-drill-vm --rehearse-bootstrap --repo <checkout>` runs H7.15c's
host half: `bootstrap-host.sh` rebuilds daniel-box in this guest. It is run by hand and never
scheduled. [The host packages runbook](../deploy/host-packages.md), *The guest drill*, has the command and
the pass check. This section holds what the code does.

- **Before the guest exists.** The orchestrator renders `homelab-daniel-box` and
  `homelab-updater` from the checkout with its `.venv/bin/python`. Every `.service`, `.timer`
  and `.socket` the render ships or enables goes into the mask list, less the four units the
  guest keeps. `homelab-updater` is rendered because daniel-box's package enables its timer.
- **What runs.** After the fence check it ships `files/bootstrap-drill-guest-run.sh` and the mask
  list, and nothing else. The guest renames itself `daniel-box`, clones GitHub at the checkout's
  `HEAD`, and runs `bootstrap-host.sh` to step 4. Then come the deviations, the full run and the
  start, which moves the CoreDNS marker aside until k3s has created Deployment `coredns`. The four
  long steps run detached, and the orchestrator polls each one's exit file over fresh ssh sessions
  for `hypervisor_bootstrap_drill_step_deadline`.
- **What it leaves alone.** It stages no cluster token and no R2 credential. It writes no stamp and
  no textfile verdict, and it ignores `hypervisor_etcd_drill_armed`, as the SUC rehearsal does.
- **Not proven.** The guest has 2 GiB and two virtual CPUs, the drill guest's size. It skips the token and
  signing-key restores, and Flux never runs in it.

## Why nothing in the cluster reads this drill's local stamp

Nothing in the cluster reads the full drill's local stamp. Each drill reports through the
textfile verdict its own unit writes on its own host, and the full drill's
evidence is the two textfile verdicts and `/var/log/etcd-restore-drill/<run-id>/` on
daniel-server, not a value the cluster polls.

## Why libvirt's `default` network is stopped

Installing `libvirt-daemon-system` brings up a `default` NAT network and `virbr0` with its own
NAT and forward rules, and daniel-server already runs k3s's flannel and kube-router chains. A
third writer of firewall state arriving as a side effect of a package install is the same class
of problem as the Docker reinstall that preceded this role, so the package retires that network's
`autostart` link and `etcd-drill-prepare` stops it. The staging network is declared explicitly; this
makes sure nothing else is.
