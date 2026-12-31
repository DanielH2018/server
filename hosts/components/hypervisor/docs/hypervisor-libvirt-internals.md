# Virtual Machines on daniel-server

daniel-server runs KVM and libvirt for one job: throwaway guests that drill restores. A weekly
timer restores an etcd snapshot in a guest behind a network fence, then deletes the guest. No guest
runs between drills. `hosts/components/hypervisor/CLAUDE.md` holds the editing rules, and
[k3s etcd restore](../../../../docs/recovery/k3s-etcd-restore.md) is the restore the drill runs.

## What the drill does

`homelab-etcd-restore-drill.timer` on daniel-server runs `/usr/lib/homelab/etcd-restore-drill-vm`
every Tuesday at 15:20 UTC. A failed drill runs once more a minute later, and the second
result is the verdict.

It reports two verdicts:

| Check | DOWN means | Read |
|---|---|---|
| `etcd-restore-drill-vm` | A preflight, the fence, the restore or the agent join failed. Critical | `/var/log/etcd-restore-drill/<run-id>/` |
| `etcd-restore-drill-egress-fence` | The fence leaked, or a fenced range went unmeasured | `egress-fence.log` in the same directory |

Nothing reads the drill's local stamp. The two textfile verdicts are what alert.

## How the drill guest is built and torn down

The host package ships the domain XML and the cloud-init templates. `etcd-drill-prepare` runs before
each drill and makes the base image, the pinned host key and the seed ISO, which no package can
ship.

The drill makes a disk from the base image, `virsh create`s the guest from the XML, runs the drill,
then destroys the guest, deletes the disk and stops the network on every exit path. Nothing `virsh define`s it, so no
restored etcd database, token copy or R2 credential outlives a run.

The guest's host key is pinned, not accepted on first connect. A fresh disk every run would mean a
new key every run, and then anything on the bridge could answer for the address.
`etcd-drill-prepare` generates the key, seeds it through cloud-init's `ssh_keys`, and the drill
connects with `StrictHostKeyChecking=yes`.

The base image's checksum is pinned (`hypervisor_base_image_sha256` in
`hosts/components/hypervisor/defaults/main.yml`). Upstream moves the image about monthly, and a
host without the pinned image then fails here until someone re-pins it.

## What ships into the drill guest, and where each piece comes from

- daniel-server's own `/usr/local/bin/k3s`, the same version as the server that wrote the snapshot.
  The drill prints the snapshot's recorded node versions beside it.
- `K3S_TOKEN` from the k3s-agent unit's environment file. It equals the server's `token` when no
  `--agent-token` is set, and a wrong one fails the restore stage loudly. The k3s installer writes
  the file at the agent's first join, and nothing rewrites it. **After a server token rotation, the
  drill fails until the operator updates the file.**
- The R2 write credentials, which `homelab-secrets` renders to memory behind
  `/etc/homelab/etcd-drill-s3.env`. So these credentials sit on this host as well as on daniel-box.

`k3s server --cluster-reset` cannot run beside a live k3s. The guest looks like a k3s server node
whose k3s is stopped, and `files/etcd-drill-guest-run.sh` restores into it.

`/var/log/etcd-restore-drill/<run-id>/` outlives the run: the drill's output, `restore.log`,
`server.log`, `agent.log` and `egress-fence.log`. The drill prunes it after
`hypervisor_etcd_drill_log_retention_days`.

## The agent guest

A second guest, `etcd-drill-agent`, joins the restored scratch server as a k3s agent. It renders
from the same domain template, `templates/etcd-drill-domain.j2`, and boots from the same seed, so
it has the same pinned host key. Its name, MAC and disk differ.

- **Its address** comes from the dynamic range, with no DHCP reservation. The drill reads the lease
  with `virsh domifaddr --source lease`.
- **What ships into it.** daniel-server's `k3s` binary and `K3S_TOKEN`, written as
  `/etc/etcd-drill-agent.env` for `systemd-run`'s `EnvironmentFile`, so the token never appears in
  a command line. It gets no R2 credential.
- **What runs.** `k3s agent --server https://<drill guest>:<PORT> --node-name etcd-drill-agent
  --disable-apiserver-lb`, as the transient unit `etcd-drill-agent`. The port is the drill script's
  own `PORT`. `--disable-apiserver-lb` keeps the agent on the scratch server, because the restored
  `kubernetes` endpoints still name daniel-box.
- **What keeps restored workloads off it.** A kubelet runs every pod bound to its node. The node
  name is one the snapshot does not hold, and both k3s stages of the drill run with
  `--disable-scheduler`. The drill fails if a restored pod is bound to the node anyway. A restored
  pod carries real credentials, and the guest has internet access.
- **What it proves.** An agent with the cluster token trusts the restored CA and gets its
  certificates from the restored server. It does not prove daniel-server's own rejoin under its
  node name and node password.

## The egress fence

The guests need the internet for R2 and nothing on the LAN. A libvirt nwfilter,
`hosts/components/hypervisor/templates/staging-nwfilter.xml.j2`, drops guest traffic to the LAN,
the cluster's pod range and its Service range.

**Do not replace it with a UFW `route deny`.** libvirt's own FORWARD accept runs before UFW's
forward chain, so `ufw status` lists such a rule and it blocks nothing.

A libvirt nwfilter applies to an interface only when the interface is created. The drill's guest
gets a new tap device every run, so it always starts fenced.

### Each drill measures the fence

`fence_check` in `etcd-restore-drill-vm.sh.j2` dials the fenced ranges and an internet control
target from inside each guest. It runs before either guest gets the cluster token or the R2
credentials, so a leak aborts the run with nothing staged.

- The evidence is `egress-fence.log`, and the verdict is on the run's `status=` syslog line:
  `fence=hold`, or `fence=hold,unproven=<labels>`.
- `unproven` means a target answered from neither the guest nor daniel-server, so the target moved.
  It does not show that the fence held. The restore drill itself continues.
- A lost internet control fails the fence too, because a guest that can reach nothing proves
  nothing.
- The cluster targets each have a control dial from daniel-server. The pod address comes from
  `ip neigh show dev cni0`, taking the first neighbour daniel-server can ping. The Service-range
  target is the `kubernetes` Service, which no NetworkPolicy reaches.

The fence has its own check so that an unmeasured range cannot hide inside a passing drill.

- `report_fence` writes the verdict before the two paths that end the run, so a leak is reported.
  It also logs a `fence=<status>` syslog line.
- `down` covers both a leak and an unproven range. `up` needs every fenced range dialled and
  refused, with the control reachable. The message names the targets.
- A run that dies before this step writes nothing, and the check's deadline then expires.
- It is neither critical nor emailed. A leak already fails the critical drill check, and what is
  left is a probe whose target moved.

## The network, `staging`

The guests sit on a libvirt network called `staging`, on `192.168.140.0/24`. The range was chosen
against what daniel-server routes: the LAN, the k3s pod and Service ranges, two bridges a removed
Docker install left, and libvirt's `default` network. It is outside `10/8`, so a future k3s range
cannot grow into it.

The package installs the network and filter XML under `/usr/lib/homelab/etcd-drill/`, and
`etcd-drill-prepare` defines both from there before each run. Do not edit
`/etc/libvirt/qemu/networks`, which is libvirt's own store.

The network runs only during a run. The orchestrator starts it before the guests and stops it on
every exit path, so `virbr-stage` does not exist between runs. To look at it, run
`sudo virsh net-info staging`.

`tests/staging/test_staging_network.py` renders the XML and checks it. Nothing else in the repo
validates libvirt XML.

**Keep the name `staging`.** Renaming it would mean destroying and rebuilding the bridge.

### libvirt's UUID rules

- **The templates pin both UUIDs.** libvirt refuses to define a network or filter under a name that
  already exists with another UUID, even after `net-undefine`. Without a pinned `<uuid>` it makes a
  new one every time, so every define after the first fails.
  `hypervisor_staging_net_uuid` holds the live network's UUID.
- Redefining a filter applies it again to every interface that uses it, so a rule change needs no
  guest restart.
- Redefining the network changes only the saved config, which the next start reads.
- **libvirt refuses to remove a filter that a guest uses** (`nwfilter is in use`). To clear a
  stray filter, run `virsh destroy` on the domain that holds it, then `virsh undefine`. The next
  `etcd-drill-prepare` defines it again.

### libvirt's `default` network stays stopped

Installing `libvirt-daemon-system` brings up a `default` NAT network with its own firewall rules,
on a host that already runs k3s's flannel and kube-router chains. `etcd-drill-prepare` stops that
network before each drill.

## The trial of a new k3s version

`sudo /usr/lib/homelab/etcd-restore-drill-vm --k3s-version v1.38.0+k3s1` runs the weekly drill with
that release in both guests. It answers whether the new version restores the newest real snapshot,
serves its objects and takes an agent. Run `sudo /usr/lib/homelab/etcd-drill-prepare` first. It is
run by hand and never scheduled.

- **The binary** comes from the k3s release on GitHub and must match the release's own checksum
  file. It runs only in the guests.
- **What it hands over.** The token and the R2 credentials, as in the weekly drill, and after the
  same fence check.
- **What it leaves alone.** No stamp and no textfile verdict, so a trial never counts as the weekly
  drill. The exit code is the result, and a failure is not tried twice.
- **Not proven.** The guests run no Longhorn, no add-ons and no upgrade of a running node.

## The SUC rehearsal mode

`/usr/lib/homelab/etcd-restore-drill-vm --rehearse-suc` rehearses the `system-upgrade` Plan, which
the system-upgrade controller (SUC) uses to upgrade k3s, on this guest before it touches
production. It is run by hand and never scheduled. It also takes `--repo`, `--rendered` and
`--expect upgrade|red`; `--help` lists the rest. On a host that has not drilled yet, run
`/usr/lib/homelab/etcd-drill-prepare` first.

- **What runs.** The script builds the guest behind the same fence, ships a guest-side script and
  the rendered bundle, and installs k3s at `--guest-version` from the release installer, checked
  against the pinned sha256. A registry pod and Flux's `source-controller` and
  `kustomize-controller` follow. The guest pushes the bundle to that registry and applies an
  OCIRepository and the rendered Kustomization.
- **What it changes in the Plan.** `files/suc_rehearsal.py` points the Plan's
  `kubernetes.io/hostname` clause at the guest and drops `prepare`. It also drops the
  Kustomization's `dependsOn`, `postBuild` and `decryption`, which the guest cannot resolve.
- **What it refuses:** a Plan with no hostname clause, a Kustomization with no `healthCheckExprs`,
  and a placeholder left in the bundle. Each would let a run pass without testing the Plan.
- **`--expect upgrade` passes** when the node's `plan.upgrade.cattle.io/<plan>` label equals the
  Plan's `latestHash`, the kubelet reports the Plan's version, and the Kustomization reads Ready at
  the pushed revision.
- **`--expect red` passes** when that Kustomization is not Ready and the Plan's own `Complete`
  condition is `False` with reason `JobFailed`. A Kustomization that is red for another reason
  does not pass. `rehearsal-verdict.txt` holds its reason and message.
- **What it leaves alone.** No cluster token, no R2 credential, no stamp and no textfile verdict, so
  a rehearsal never counts as the weekly drill. It takes the drill's lock, and ignores
  `hypervisor_etcd_drill_armed`, the timer's switch.
- **Evidence.** The run directory also holds `rehearsal-snapshot.json` and `rehearsal-state.txt`.
- **Not proven.** The guest has one node and no Longhorn. It proves the server Plan and the Flux
  apply, not the gates or the agent's wait.

## The bootstrap drill mode

`/usr/lib/homelab/etcd-restore-drill-vm --rehearse-bootstrap --repo <checkout>` rebuilds daniel-box
in this guest with `bootstrap-host.sh`. It is run by hand and never scheduled.
[The host packages runbook](../../../../docs/deploy/host-packages.md), *The guest drill*, has the command and the
pass check. This is what the code does:

- **Before the guest exists,** it renders `homelab-daniel-box` and `homelab-updater` from the
  checkout with its `.venv/bin/python`. Every `.service`, `.timer` and `.socket` the render ships or
  enables goes into a mask list, less the four units the guest keeps.
- **What runs.** After the fence check it ships `files/bootstrap-drill-guest-run.sh` and the mask
  list, and nothing else. The guest renames itself `daniel-box`, clones GitHub at the checkout's
  `HEAD`, and runs `bootstrap-host.sh` to step 4. The guest-local deviations, the full run and the
  start follow. The start moves the CoreDNS marker aside until k3s has created the `coredns`
  Deployment. The long steps run detached, and the drill polls each one's exit file over new ssh
  sessions for up to `hypervisor_bootstrap_drill_step_deadline`.
- **What it leaves alone.** No cluster token, no R2 credential, no stamp and no textfile verdict.
- **Not proven.** The guest has 2 GiB and two virtual CPUs. It skips the token and signing-key
  restores, and Flux never runs in it.

## Why it works this way

- **2026-08-27.** A guest reached the whole LAN through daniel-server. A UFW `route deny` deployed,
  showed in `ufw status` and blocked nothing, so the fence is an nwfilter.
- **2026-09-29.** A persistent staging guest was removed, and only the drill's transient guests
  remain. The fence measurement moved into the drill, because a guest exists only while one runs.
- **The fence's own check.** A leak once named only the restore drill, and an unproven target
  alerted nowhere.
- **2026-12-01.** The Service-range target was an app that a NetworkPolicy closed to daniel-server
  too, so the drill read it as unproven. The target is the `kubernetes` Service.
