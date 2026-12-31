# Upgrading k3s

Merging the k3s pin is the upgrade. SUC applies the merged pin to daniel-box and daniel-server,
and on this single-server cluster that restarts daniel-box, the only control-plane node. The
operator therefore chooses when the upgrade happens by choosing when to merge. SUC upgrades daniel-pi5
last, and nothing waits for it (*daniel-pi5 upgrades last* below).
Renovate raises the PR,
and the `k3s-io/k3s` package rule in `renovate.json` blocks its automerge, so the daily
unattended `/renovate-prs` run can never land it. This page is what an operator follows before
and after merging.

Renovate raises k3s patch releases only. An `allowedVersions` cap on `k3s-io/k3s` holds k3s at
the minor whose Kubernetes schemas are vendored under `scripts/validate/schemas/kubernetes.io/`,
because `test_vendored_core_schemas_match_the_cluster` fails a k3s pin that names a different
Kubernetes tag from the one the schemas came from. The schemas are Kubernetes' own
OpenAPI files, so they exist the day the release does. A minor upgrade is one PR that moves
`k3s_version`, `k3s_install_script_sha256`, `K8S_SCHEMA_VERSION` and the cap together, then runs
`uv run python scripts/validate/refresh_vendored_schemas.py` to vendor the new tag's schemas,
then follows this page before merging. A patch bump needs the refresh too, because the test
compares the full tag. `test_renovate_k3s_cap_follows_the_schema` holds the cap one minor above
the schema.

The pin is `k3s_version` in `k8s/roles/system-upgrade/defaults/main.yml`. It covers all three nodes.
The system-upgrade-controller (SUC) writes the version of each. Its `k3s-server` Plan selects
daniel-box, its `k3s-agent` Plan selects daniel-server, and its `k3s-pi` Plan selects daniel-pi5.
Each Plan replaces its node's binary.

`hosts/bootstrap-host.sh` installs k3s on a fresh host only. It holds a copy of the version, the
installer's URL and its sha256, and `hosts/lib/tests/bootstrap/test_bootstrap_host_pins.py` holds
the copy equal to those defaults. The installer is `install.sh` from that same release tag. A wrong
sha256 stops the script before the installer runs. So a bump has a second literal to finish by
hand. Refresh the default with this command, then copy the value into `hosts/bootstrap-host.sh`:

```bash
uv run python scripts/validate/asset_pins.py --refresh k3s-io/k3s
```

## Sequence at a glance

Merging the pin upgrades daniel-box and daniel-server through SUC, so the merge comes before either verification.
An agent newer than its server is unsupported. The `k3s-agent` Plan's `prepare` therefore runs in
`agent` mode, which waits for the `k3s-server` Plan before it lets daniel-server upgrade.
Merging parks nothing: see *After merging the pin* below.

1. Pass the gates.
2. Record pre-upgrade state.
3. Merge the pin. SUC upgrades daniel-box, then daniel-server, then daniel-pi5. The pin writes no `manual_plane`
   line. Take a cluster snapshot just before you merge a **minor** bump (*Before you merge a
   minor bump*).
4. Verify the server by its node label and version.
5. Verify the agent by its node label and version.

## The gates — before any install

Each one is a stop condition, not a checklist item. They run as one script, in order, and the
exit code names the first gate that refused — so a skipped gate is impossible and a failed one
is a number rather than a paragraph:

```bash
uv run python scripts/deploy_tools/runbook_gates.py k3s-upgrade
```

Exit 0 means all four passed. Exit 1–4 is the gate that failed, and the script prints what it
found. Exit 69 means the cluster could not be asked: no readable kubeconfig, or a kubectl that
serves the staging cluster (`scripts/lib/kubectl.py` refuses that rather than grading it). It
also means the `DEPLOY_HOLD` variable could not be read, which is not a hold.

1. **No degraded Longhorn volume.** A degraded volume plus a node restart is how the last good
   replica goes. `detached`/`unknown` is normal for an idle volume; `degraded` (or `faulted`)
   is not. A list of no volumes at all fails the gate, because the cluster always holds some.
2. **No Longhorn backup mid-flight.** A restart aborts it and the retry storm follows.
3. **`DEPLOY_HOLD` reads `none`.** A hold means a previous promotion already failed its health
   gate, and this upgrade would land on top of that. The gate reads the repository variable, so
   a missing or empty value fails it rather than reading as no hold.
4. **daniel-box and daniel-server Ready.** The gate does not read daniel-pi5.

Gates 1, 2 and 4 are the checks in `hosts/lib/k3s_gates.py`. Each upgrade Plan's `prepare`
container runs the same ones on the host.

## Read the release notes for what this cluster actually runs

k3s release notes lead with warnings about bundled components. Three of them are disabled here
(the `disable` list in `k3s_server_config`, `hosts/components/k3s-server/component.yml`), so a warning
about the bundled Traefik chart, klipper-lb or local-path does not apply. Traefik is a repo-owned
role, and its chart version has nothing to do with the k3s pin.

What does apply: the Kubernetes minor itself, containerd, runc, flannel, CoreDNS and etcd. A patch
bump moves those within a minor. A **minor** bump additionally needs Longhorn's support matrix
checked, and Longhorn upgraded on its own ladder first — that is `docs/recovery/upgrades/longhorn-upgrade.md`, a
separate procedure with a separate pin (`k3s_longhorn_version`).

## Before you merge a minor bump

A minor cannot be downgraded, so a failed one goes back through `docs/recovery/k3s-etcd-restore.md`,
and every change the cluster made after the snapshot is lost. Take a snapshot on the spot
(**operator-only**), read its name, and run the gates of the restore on it. Merge when they pass:

```bash
sudo k3s etcd-snapshot save
kubectl get etcdsnapshotfiles.k3s.cattle.io --sort-by=.status.creationTime \
  -o custom-columns=NAME:.spec.snapshotName,LOCATION:.spec.location,READY:.status.readyToUse \
  | tail -2
uv run python scripts/deploy_tools/runbook_gates.py etcd-restore <snapshot-name>
```

[The Ubuntu upgrade page](ubuntu-upgrade.md) explains what the save prints. Nothing prunes a snapshot
taken by hand. A week after the upgrade, delete it with
`sudo k3s etcd-snapshot delete <snapshot-name>`. R2 refuses the delete of its copy for the first 7
days.

A patch bump can merge at any time, because a node can go back to the older patch by hand
(*Rollback*).

## Record pre-upgrade state

The upgrade is verified by diff, so capture the "before" while it still exists.

```bash
kubectl get nodes -o wide
kubectl -n longhorn-system get volumes.longhorn.io \
  -o custom-columns='NAME:.metadata.name,STATE:.status.state,ROBUST:.status.robustness'
kubectl get svc -A --field-selector spec.type=LoadBalancer -o wide
uv run python scripts/diagnostics/probe.py monitors
systemctl show k3s -p ExecMainStartTimestamp
ssh daniel-server 'systemctl show k3s-agent -p ExecMainStartTimestamp; sha256sum /usr/local/bin/k3s'
```

## Before the Plan first selects a node (**operator-only**)

SUC's `prepare` container reads the API as the `k3s-plan` ServiceAccount. Impersonating it needs
more than the read-only account holds, so no agent runs these. Each must print `yes`.
The list is the API paths `hosts/lib/k3s_gates.py` reads in its two `prepare` modes. No check
holds it, so a change to those paths updates it by hand.

```bash
cd /home/ubuntu/server && sudo k3s kubectl auth can-i list volumes.longhorn.io --as=system:serviceaccount:system-upgrade:k3s-plan
cd /home/ubuntu/server && sudo k3s kubectl auth can-i list backups.longhorn.io --as=system:serviceaccount:system-upgrade:k3s-plan
cd /home/ubuntu/server && sudo k3s kubectl auth can-i list nodes --as=system:serviceaccount:system-upgrade:k3s-plan
cd /home/ubuntu/server && sudo k3s kubectl auth can-i get deployments.apps/coredns --as=system:serviceaccount:system-upgrade:k3s-plan -n kube-system
cd /home/ubuntu/server && sudo k3s kubectl auth can-i get leases.coordination.k8s.io/kube-controller-manager --as=system:serviceaccount:system-upgrade:k3s-plan -n kube-system
cd /home/ubuntu/server && sudo k3s kubectl auth can-i get plans.upgrade.cattle.io/k3s-server --as=system:serviceaccount:system-upgrade:k3s-plan
```

## Upgrade the server node

SUC upgrades daniel-box. Merging a `k3s_version` bump makes Flux apply the `system-upgrade` tag,
the `k3s-server` Plan resolves the new version, its `prepare` container waits for the gates, and
the upgrade container replaces the binary. No hand command is part of the upgrade.
The apiserver, Traefik's ingress path and Pi-hole DNS go away for the length of the restart,
because they all sit behind this node.

The server's flags are daniel-box's package's: they live in
`hosts/components/k3s-server/component.yml`, and a change goes live at the Sunday reboot.

Widening the Plan is a selector change only, so it keeps the Plan's version and hash. The
Kustomization can read Current before any Job exists. The evidence is the node: its
`plan.upgrade.cattle.io/k3s-server` label equals the Plan's `status.latestHash`, the Job shows a
`completionTime`, and `ExecMainStartTimestamp` for `k3s` did not move.

```bash
kubectl -n system-upgrade get plans -o custom-columns='NAME:.metadata.name,HASH:.status.latestHash,VERSION:.status.latestVersion'
kubectl get nodes -L plan.upgrade.cattle.io/k3s-server
kubectl -n system-upgrade get jobs -o custom-columns=NAME:.metadata.name,DONE:.status.completionTime
systemctl show k3s -p ExecMainStartTimestamp
```

A **minor** bump first passes the guest rehearsal
(`hosts/components/hypervisor/docs/hypervisor-libvirt-internals.md`, *The SUC rehearsal mode*), and
its PR body quotes the result. A patch bump needs no rehearsal.

Verify before touching the agent:

```bash
kubectl get nodes -o wide                    # daniel-box on the new version, Ready
kubectl -n kube-system get pods              # CoreDNS and metrics-server Running
uv run python scripts/diagnostics/probe.py targets
dig +short @10.0.0.243 <a-known-name>        # Pi-hole answering on its MetalLB VIP
```

### Move CoreDNS to the image the new k3s bundles

`k3s_server` does not move the CoreDNS image. The `coredns.yaml.skip` marker stops k3s applying
its bundled CoreDNS add-on, so the Deployment keeps the image it had before the upgrade.
Flux applies the k8s `coredns` role, and the role's `coredns_image` pin is the only thing that
moves the image. No task on the host reads the staged manifest any more. A k3s bump therefore
carries the CoreDNS port in the same PR as the `k3s_version` move:

1. Read k3s's manifest at the new tag, and diff it against the old tag. The tag's `+` is
   `%2B` in the URL:
   `gh api -H 'Accept: application/vnd.github.raw' 'repos/k3s-io/k3s/contents/manifests/coredns.yaml?ref=<tag>'`.
2. Port each change into `k8s/roles/coredns/`. The image goes into `coredns_image`
   as `repo:tag@sha256:<digest>`, and the `Corefile` into
   `templates/config/coredns-corefile.j2`, without k3s's two
   `import /etc/coredns/custom/` lines. Everything else goes into the
   Deployment, Service and RBAC templates, with each `%{...}%` placeholder written as the value
   k3s substitutes on this cluster.
   Renovate does not touch this pin, so move its digest by hand. A pin whose tag moved and whose
   digest did not would keep the node pulling the old image by that digest. To read the tag's
   index digest, run
   `curl -fsS https://hub.docker.com/v2/repositories/rancher/mirrored-coredns-coredns/tags/<tag> | jq -r .digest`.
3. Move the excerpt and its label in
   `hosts/tests/k3s/test_coredns_image_follows_bundled_manifest.py` to the new tag, and record the
   new tag's digest in its `_DIGESTS`. The test fails until the label equals `k3s_version`,
   the excerpt's tag has a recorded digest, and the pin equals that tag at that digest.
4. Read the image the new pod runs for a uid change. The Deployment pins
   `runAsUser: 65532` beside `runAsNonRoot`, so an image whose `USER` moved refuses to start.
5. Merge through `land.sh`, which is the apply. A pod-template change rolls the two
   replicas, which sit on different nodes, so one keeps answering.

```bash
kubectl -n kube-system get deploy coredns -o jsonpath='{.spec.template.spec.containers[0].image}'
uv run python scripts/diagnostics/probe.py health coredns
```

#### Break-glass: a bad CoreDNS revision (**operator-only**)

Flux resolves GHCR through the cluster DNS it owns, so a revision that breaks CoreDNS can block
its own fix. The `coredns` tag is forward-only, so a failed revision holds and `prod` does not
reset into a fetch that needs the DNS that just failed.

1. Annotate the CoreDNS objects in the cluster, so `kustomize-controller` skips them:
   `sudo k3s kubectl -n kube-system annotate deployment/coredns configmap/coredns service/kube-dns kustomize.toolkit.fluxcd.io/reconcile=disabled`.
2. Render the `coredns` tag at the `last-good` SHA, from a checkout of that SHA, with
   `uv run python scripts/renderer/homelab_render.py cluster --out <out> --role coredns`.
   Then apply it:
   `sudo k3s kubectl apply -k <out>/cluster/coredns`.
   `probe.py landing` prints `last-good`.
3. Fix forward through a PR. Wait until the `coredns` Kustomization's
   `status.lastAppliedOriginRevision` names the fix or a descendant of it, then remove the
   annotation from each object with
   `sudo k3s kubectl -n kube-system annotate deployment/coredns configmap/coredns service/kube-dns kustomize.toolkit.fluxcd.io/reconcile-`.

Until step 3, `probe.py landing` lists each object that still carries the annotation.

## Upgrade the agent node

SUC upgrades daniel-server. The `k3s-agent` Plan resolves the same version as the server Plan.
Its `prepare` container runs the gates in `agent` mode, which first waits for the `k3s-server`
Plan to finish, and then the upgrade container replaces the binary. No hand command is part
of the upgrade.

Do not run `hosts/bootstrap-host.sh` to upgrade. It runs the installer only for a missing
binary or a version other than its pin. The agent's flags are daniel-server's package's: they live in
`hosts/components/k3s-agent/component.yml` and take effect at the agent's next start.

The evidence is the node, as for the server: its `plan.upgrade.cattle.io/k3s-agent` label equals
the agent Plan's `status.latestHash`, the Job shows a `completionTime`, and
`kubectl get nodes -o wide` shows daniel-server on the new version. A selector-only change, such
as the one that first selected daniel-server, also leaves the agent's `ExecMainStartTimestamp` where it was.

```bash
kubectl -n system-upgrade get plans -o custom-columns='NAME:.metadata.name,HASH:.status.latestHash,VERSION:.status.latestVersion'
kubectl get nodes -L plan.upgrade.cattle.io/k3s-agent
kubectl -n system-upgrade get jobs -o custom-columns=NAME:.metadata.name,DONE:.status.completionTime
kubectl get nodes -o wide
ssh daniel-server 'systemctl show k3s-agent -p ExecMainStartTimestamp'
```

Restarting the agent is ungraceful from Longhorn's point of view: `kubectl drain` and `cordon` are
write verbs, and the ServiceAccount available here is read-only, so there is no drain step to run.
Every replica on daniel-server detaches and reattaches. That is the single riskiest moment in this
procedure, and the reason gate 1 exists. Kubelet's graceful node shutdown does not help here.
It runs when the host shuts down, through the systemd-logind delay lock, and a restart of
k3s-agent is not a host shutdown. A reboot of daniel-server is graceful: kubelet stops the
workloads, then Longhorn, then the system pods, by the groups in `k3s_graceful_shutdown`
in `hosts/components/k3s-server/component.yml`. That holds only while kubelet holds the delay
lock. To check it, run `systemd-inhibit --list` on daniel-server: it lists a kubelet `shutdown`
lock in `delay` mode. kubelet takes the lock at start, so a restart of k3s-agent is also what
re-arms it.

## daniel-pi5 upgrades last

SUC upgrades daniel-pi5 through a Plan of its own, `k3s-pi`. Flux applies that Plan once the other
two are Complete. The Plan's Job then waits until daniel-pi5 is Ready, its disk has 2 GiB free and
daniel-box runs the new version. The Job checks the k3s it is about to install against
`k3s_binary_sha256_arm64`, and refuses one that differs.

Nothing waits for daniel-pi5. A deploy, the other nodes' upgrades and the windowed restart all go
on while it is off or failing. The Job of a Pi that is off waits, and runs when the Pi is back.

The evidence is the node, as for the others: its `plan.upgrade.cattle.io/k3s-pi` label equals the
Plan's `status.latestHash`.

```bash
kubectl -n system-upgrade get plan k3s-pi -o custom-columns='HASH:.status.latestHash,APPLYING:.status.applying'
kubectl get node daniel-pi5 -L plan.upgrade.cattle.io/k3s-pi
```

### When daniel-pi5 stays on the old version

`K3sNodeVersionSkew` names daniel-pi5 after 24 hours on another version than daniel-box, and
`K3sUpgradeJobFailed` names it when the Job fails. Read the Job's pod first:

```bash
kubectl -n system-upgrade logs -l upgrade.cattle.io/plan=k3s-pi --all-containers --prefix
```

- **A `waiting:` line** names what the Job waits for. Fix that, and the Job goes on by itself.
- **A `REFUSED:` line** names a k3s binary whose sum is not the release's. Compare
  `k3s_binary_sha256_arm64` with the `k3s-arm64` line of the release's `sha256sum-arm64.txt`.
- **The Job failed.** SUC does not run it again by itself. Fix the cause, then pause daniel-pi5 and
  resume it (*Pause and resume*), which starts a new Job.
- **k3s does not start on daniel-pi5.** Put a good binary back with the hand steps of *Rollback*.

## Verify the change, not just the workload

A Ready node proves the kubelet came back. It does not prove the storage under it survived.

```bash
# Every volume back to attached/healthy, with the count matching the pre-upgrade capture.
kubectl -n longhorn-system get volumes.longhorn.io \
  -o custom-columns='NAME:.metadata.name,STATE:.status.state,ROBUST:.status.robustness'

# No filesystem went read-only. An iSCSI keepalive stall during the restart surfaces as a
# read-only ext4 mount inside a pod that still reads Running, and a read-only remount does
# not clear on a rollout restart — it needs a scale-to-0 and a detach.
uv run python scripts/diagnostics/probe.py monitors

# The MetalLB VIPs, tested from a host that is NOT the announcer. ETP-Local VIPs have
# blacked out twice on a node rejoin with every host-local probe green.
```

## After merging the pin

A pin change reaches no host's setup plane. The pin lives in the Flux-owned
`system-upgrade` role, so a bump routes to the `system-upgrade` tag, which `land.sh`
waits on through promotion. The
three Plans select the three nodes, so merging the pin upgrades each through SUC and no hand
apply is owed. The landing does not wait for daniel-pi5.

`flux/system-upgrade` turns Ready within seconds of `k3s-server` and `k3s-agent` reading `Complete`. The health
check polls every 5 seconds and survives the server restart, so do not restart
`kustomize-controller` while an upgrade runs. A restart cancels the running checks, Flux posts
`flux/system-upgrade` and `flux/soak` as failed, and `promote`'s verify then sets `DEPLOY_HOLD`.

The upgrade can leave one thing stuck, and it needs the operator: **`DEPLOY_HOLD` stays set
after a failed verify.** Clear it once those two Plans read `Complete` and every Kustomization is
Ready, then re-run the same `land.sh` command.

The primary
checkout needs no hand `git pull --ff-only`: `homelab-checkout-sync.timer` fast-forwards it to
the newest green master commit every 10 minutes, and the retired deployer's `local..origin`
range no longer exists to cancel.

## Rollback

SUC's `upgrade.sh` refuses an older binary, so a lowered Plan fails its Job and a re-pin alone
does not downgrade a node. Pause SUC on all three nodes
(`homelab/k3s-upgrade-paused` on each node, or an empty `system_upgrade_nodes`). Downgrade the
agents daniel-server and daniel-pi5 by hand first, then daniel-box, so no agent is newer than its
server. Then land a PR that lowers `k3s_version` and sets
`k3s_downgrade_acknowledged` to the same value in
`k8s/roles/system-upgrade/defaults/main.yml`. Without the key,
`scripts/validate/cluster_pins.py` refuses the decrease.

To downgrade a node by hand (**operator-only**), download the older release's `k3s` binary and its
`sha256sum-amd64.txt`, check the sum, run `sudo install -m 0755 k3s /usr/local/bin/k3s`, then
restart the node's k3s unit. daniel-pi5 takes `k3s-arm64` and `sha256sum-arm64.txt`. Do not use the installer: it rewrites `k3s-agent.service.env` from the
caller's variables, which drops the agent's URL and token. Once the lowered pin has promoted, remove
the pause from all three nodes.

This holds **within a minor version**. Across a minor it does not: Kubernetes does not support
downgrading the control plane, and a stored-object schema written by the newer apiserver may not be
readable by the older one. For a minor bump the recovery path is `docs/recovery/k3s-etcd-restore.md`, not a
re-pin.

k3s takes automatic etcd snapshots (the cluster runs with `--cluster-init`). *Before you merge a minor
bump* has the command that lists the newest.

## Apply a k3s setting before Sunday

A merged k3s setting reaches the host within minutes, and k3s reads it at its next start. To apply
an urgent one sooner, restart k3s by hand on daniel-box (**operator-only**). DNS, sign-in and every
site are away for up to a minute.

1. Check the cluster. Go on only when the gate prints `PASS`:

    ```bash
    sudo python3 /usr/lib/homelab/k3s_gates.py host --server https://127.0.0.1:6443 \
      --token-file /run/credstore/k3s_readonly_token \
      --ca-file /var/lib/rancher/k3s/agent/server-ca.crt
    ```

1. Restart it:

    ```bash
    sudo systemctl restart k3s
    ```

`K3sUnplannedRestart` fires for a restart by hand and clears an hour after the start. When the
command does not return, follow [the break-glass
scenario](../break-glass.md#scenario-systemctl-restart-k3s-never-returns-after-an-api-server-flag-change).

## Pause and resume

Each lever is **operator-only**, except the pull request:

| What stops | Pause | Resume |
|---|---|---|
| SUC on one node, at once | `sudo k3s kubectl label node <n> homelab/k3s-upgrade-paused=true` | the same command with `homelab/k3s-upgrade-paused-` |
| SUC on every node, daniel-pi5 included | a PR that sets `system_upgrade_nodes: []` | a PR that restores the list |
| Every package change on one host | `sudo systemctl mask --now homelab-updater.timer` | `sudo systemctl unmask homelab-updater.timer`, then `start` it |

### Check a node's binary after a pause

`system-upgrade-verify` compares each node's k3s binary with the pinned sum once per pin. A node
that was paused when the pin moved read `pending`, so its new binary is unchecked. After you
resume SUC on a node, wait until `kubectl get nodes` shows the pinned version on it. Then delete
the completed Jobs (**operator-only**):

```bash
sudo k3s kubectl -n system-upgrade delete job \
  -l kustomize.toolkit.fluxcd.io/name=system-upgrade-verify
```

Flux re-creates them within 30 minutes. The check passed when `kubectl -n system-upgrade logs` of
each Job says `its k3s binary matches`. A Job that fails turns `flux/system-upgrade-verify` red and
holds promotion.

## What this procedure does not serialize

Check the SessionStart
banner for live sessions before starting, and prefer a quiet window.
