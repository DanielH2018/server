# Host Packages

The host-package pipeline builds `homelab-*` Debian packages from master on daniel-box, signs
them, and serves them as an apt repository at `http://<daniel-box server_ip>:8791`. The
`builder` component of `homelab-daniel-box` installs the builder half on daniel-box; its
rules and its design are in `hosts/components/builder/CLAUDE.md`.

This page holds the procedures an operator runs when the pipeline stops or must be stopped:

- the two host-plane pages, and clearing a host's hold with either lever;
- the three stop levers: a host's timer, the builder hold, and the disarm;
- rolling a host back;
- rotating the archive key, or recovering from a revoked one;
- rebuilding a cluster node, adding a host, and upgrading a host's Ubuntu release;
- the signer's pages, and the five builder pages.

## How a package reaches a host

1. `homelab-builder.timer` runs `homelab-builder.service` every minute. The builder fetches
   master, picks the newest green first-parent commit since the last one it built, renders and
   builds every package whose render changed, and writes them to
   `/var/lib/homelab-builder/staged/` with `staged/chosen`, which names that commit.
2. Every builder run that exits 0 starts `homelab-repo-sign.service` through `OnSuccess=`. The
   signer checks every staged entry, copies the packages into
   `/var/lib/homelab-signer/repo/pool/main/`, and regenerates and signs the indexes. The
   signed `Release` carries `Valid-Until` seven days after its `Date`, and the signer re-signs
   the unchanged tree once its `Date` is 24 hours old.
3. `homelab-apt-repo.service` serves `/var/lib/homelab-signer/repo/` on port 8791. Each host's
   `homelab-updater-poll.timer` asks it for a changed index every minute, and starts
   `homelab-updater.service` once per new version of a package the host installs
   (`hosts/components/updater-poll/`). On daniel-box the signer also starts that check after
   each run that exits 0. The updater installs the newest versions and runs reconcile.
4. `homelab-updater.timer` starts the same service on its own schedule, every 5 minutes on
   daniel-box, daniel-server and daniel-pi5 and once a day on daniel-pi0. It is the fallback for a
   poll that did not start the updater, and it retries an updater run that failed.

The builder's state is `/var/lib/homelab-builder/state.json`. Its `last_built` key names the
commit it last built. `/var/lib/homelab-builder/published/` holds the render of each package as
it was last staged. The signer's state is `/var/lib/homelab-signer/state.json`, and a refused
set lands in `/var/lib/homelab-signer/refused/<UTC time>/`. Both services log to the journal:
`journalctl -u homelab-builder -u homelab-repo-sign`.

## The host packages

Each host installs `homelab-updater` and its own package. `hosts/<host>/package.yml` lists each
package's components, and its header says why. Three facts are easy to miss:

- `homelab-tools` for `arm64` ships only the tools that the Pis' packages name.
- daniel-pi5 lists no `k3s-gates`, because the Plan that
  [upgrades its k3s](../recovery/upgrades/k3s-upgrade.md#daniel-pi5-upgrades-last) carries its own
  checks.

Removing `homelab-daniel-box` deletes the files that `k3s.service`'s `ExecStart` names.

## Host-plane pages

Three Alertmanager rules in observability's `host-checks` group page on a host's updater. Each
carries the host's name as `service`, and the alert's description names what to read first.
The first two carry `severity="critical"`. The third carries `severity="warning"`.

- **`HostReconcileFailed`** fires when `homelab_host_reconcile_ok` has read 0 on a host for 15
  minutes. The updater writes 0 on every run while the host holds after a failed reconcile,
  so the alert stands through each newer version that fails too. Read `journalctl -u
  homelab-updater -u homelab-reconcile` on the host and fix the cause. When the fix is a newer
  host package, merging it is enough (*Clearing a host's hold*). Otherwise clear the hold
  with one of the updater's two levers, run as root on the host:
    - `/usr/lib/homelab/homelab-updater --clear-hold` reruns reconcile against the installed
      packages and clears the hold if it passes;
    - `/usr/lib/homelab/homelab-updater --clear-hold --install-newest` clears the hold, then
      installs the newest packages and reconciles as a timer run does. Use it when the fix is
      a newer package.
- **`HostUpdateStale`** fires when a host listed in
  `k8s/roles/observability/defaults/main.yml:observability_expected_hosts` reports no
  successful update within its `limit_seconds`. It also fires when the host's exporter is up
  and serves no success timestamp. Either must last 5 minutes. A failed fetch writes no metric, so an unreachable
  repository, a stopped `homelab-apt-repo.service`, a firewall rule, a keyring mismatch and a
  stopped timer all end here. Read `systemctl status homelab-updater.timer` and `journalctl -u
  homelab-updater` on the host. A dead exporter does not fire it: that host's `up` at 0 keeps
  the rule quiet.

- **`HostRebootOverdue`** is a warning. It fires when a host has owed a reboot for more than 8
  days, so the weekly reboot did not run or was refused (*`HostRebootOverdue`*).

Each limit exceeds the longest gap between two of the host's updater fires plus the updater's
`TimeoutStartSec`, so one failed fetch never pages.
`scripts/renderer/tests/host/test_renderer_host_update_limits.py` fails a limit the host's rendered
schedule outgrows.

### `HostRebootOverdue`

A package change has waited more than 8 days for a reboot, so the weekly reboot did not run or was
refused. Nothing is broken. The change takes effect at the next boot.

1. To see why the reboot did not run, read `journalctl -t weekly-restart` on the host.
1. When the cause is gone, reboot the host with `sudo reboot` (**operator-only**). The alert clears
   after the boot.

## Clearing a host's hold

A failed reconcile makes a host's updater write `/var/lib/homelab-updater/hold`, and
`HostReconcileFailed` pages 15 minutes later. The hold stops the updater only. No setup apply
upgrades a host's packages, but a hand `apt upgrade` still can. Each lever runs
as root on the held host, from a LAN session:

1. Read `journalctl -u homelab-updater -u homelab-reconcile` and fix the cause. Reconcile logs
   only its slow commands: `<action> still running` once one has run 5 seconds, and
   `<action> took <N>s` for one that took 1 second or more. A run its start timeout killed ends
   on the `still running` line of the action it was in, when the time ran out 5 seconds or more
   into a command or the `dpkg` lock wait. The wait for the apt transaction, post-invoke hooks
   included, runs first in `homelab-reconcile-wait.service` under its own 5-minute limit, and
   logs `wait for apt to release the dpkg lock` in the same two forms.
1. When the installed package is fine and the failure was transient, rerun reconcile. The
   command clears the hold only if reconcile passes:

    ```bash
    sudo /usr/lib/homelab/homelab-updater --clear-hold
    ```

1. When the installed package itself makes reconcile fail, merge the fix or the revert. The held
   host installs it by itself once the builder publishes it (*What a held host still installs*).
   To install it at once, or when the fix is only in a shared package such as `homelab-tools`,
   clear the hold and install the newest versions:

    ```bash
    sudo /usr/lib/homelab/homelab-updater --clear-hold --install-newest
    ```

    A failure writes the hold again. With nothing newer published, this acts as
    `--clear-hold`.

### What a held host still installs

The hold names the updater and the host package that failed. A timer run on a held host installs
a published host package newer than the one the hold names, with the newest shared packages beside
it, and runs reconcile. The fetch is the one every run makes, so an index apt cannot verify
installs nothing.

- **Each version is tried once.** The updater writes the newer version into the hold before it
  touches `dpkg`. A version that fails to install, fails reconcile or is cut off is never retried.
  The hold never moves to a lower version, so a hand downgrade does not bring a failed version back.
- **A second failure keeps the hold.** `HostReconcileFailed` goes on firing, and the updater logs
  `<package> <version> did not reconcile either, after <version> failed`.
- **A newer shared package alone does not end the hold,** because reconcile would run again on the
  host package that failed. Nor does the updater go past the hold while `dpkg --audit` lists an
  interrupted install. Both wait for `--clear-hold --install-newest`.
- **To stop a host on purpose, mask its timer** (*Stopping updates on one host*). Neither the timer
  nor the poll starts the updater then. A hold file whose content is not exactly the updater's own
  two lines also stays until `--clear-hold`.

The updater reads no other stop. `DEPLOY_HOLD` holds `promote` and never held a host package.
`scripts/validate/validate_lib/hold_case.py` runs the whole path against real apt and systemd.

## Stopping the CrowdSec probe on daniel-pi0

`docs/reference/crons.md` lists every timer, its schedule and its hosts. To list the Pi's, run
`ssh daniel-pi0 'systemctl list-timers "homelab-*"'`.

To confirm the package owns the probe and its last run succeeded, run this read-only call:

```bash
ssh daniel-pi0 'dpkg -S /usr/lib/systemd/system/homelab-crowdsec-probe.timer; systemctl show homelab-crowdsec-probe.service -p ExecMainExitTimestamp -p ExecMainStatus -p Result -p User; stat -c "%U %n" /var/log/pi-health'
```

To stop the probe for a while, run `sudo systemctl stop homelab-crowdsec-probe.timer` on the Pi.
The next package install starts it again. To stop it for good, drop the timer's `enable:` line
from the component in a package version. Reconcile stops the timer on the install that drops it.

## Stopping updates on one host

To stop one host installing anything, mask its updater timer on that host:

```bash
sudo systemctl mask --now homelab-updater.timer
```

The mask stops both routes to an install: `homelab-updater-poll.timer` keeps running, but it
starts no updater while `homelab-updater.timer` is masked. `systemctl stop` alone does not hold
it back.

Reconcile never starts or restarts a masked unit, so no later package undoes the mask.
`HostUpdateStale` fires for the host once its limit passes, which is expected. To resume:

```bash
sudo systemctl unmask homelab-updater.timer
sudo systemctl start homelab-updater.timer
```

## Stopping every publish: the builder hold

To stop the pipeline publishing anything to any host, create the hold on daniel-box:

```bash
sudo touch /etc/homelab-builder/hold
```

`sudo touch` makes the file root's, and neither service user can remove it. While it exists:

- the builder fetches and builds nothing. Its unbuilt-since series reads `reason="hold"`, so
  the metric still shows how far master has moved past the builder;
- the signer leaves `staged/` as it is and publishes nothing new. It still re-signs the
  published tree once its `Date` is 24 hours old, so a long hold never lets `Valid-Until`
  lapse on every host.

To confirm the hold took, read `journalctl -u homelab-repo-sign -n 5`. The newest run logs
`held by /etc/homelab-builder/hold`. To release the hold:

```bash
sudo rm /etc/homelab-builder/hold
```

The next builder run builds the newest green commit and stages again any set the hold kept.
The signer then publishes it. `HostPackageBuilderStalled` pages once a hold has left a
commit waiting to be built for 7200 seconds.

Use the hold for a stop of any length. **Do not mask `homelab-builder.timer` instead.** Only the
builder starts the signer, so a masked timer also stops the daily re-sign. The index then expires
after 7 days, every host refuses it, and `HostUpdateStale` fires for each host. To take the
repository down too, stop `homelab-apt-repo.service`; each host's updater then fails its fetch.

## Releasing the other hosts before the canary reports: the rollout gate

daniel-server is the only canary. A run that changes daniel-server's package and at least one
other host's stages daniel-server's alone and opens a gate at that commit. While the gate is
open, the unbuilt-since series reads `reason="canary"`, and its `sha` names the gate's commit.
The gate closes by itself once Prometheus reports daniel-server at that commit or a descendant
with `homelab_host_reconcile_ok` at 1, and the next run stages every deferred package together.
A run that leaves daniel-server's package unchanged opens no gate.

The Pi is never a canary: the operator ruled on 2026-11-12 that the Pi gets no work daniel-box
or daniel-server could do, after a Pi canary held daniel-box's package a median 18 minutes and
up to 8 hours. daniel-box runs the builder and the signer, so it is never a canary either.
`NEVER_CANARY` in `hosts/lib/builder_rollout_gate.py` names these two hosts and daniel-pi5. A
gate whose host is not in `CANARY_ORDER`, such as one an older builder opened, closes on the
builder's next run. `HostPackageBuilderStalled` pages once a gate has stayed open for 7200
seconds, like every other reason.

To close the gate before the canary reports, name the gate's commit on daniel-box. The gate's
commit is the `sha` label of the series, and a descendant of it also works:

```bash
echo <sha-from-the-canary-series> | sudo tee /etc/homelab-builder/release
sudo chmod 0644 /etc/homelab-builder/release
```

`sudo tee` makes the file root's, and the builder user cannot create or change it. The `chmod`
lets that user read it, because `tee` can leave a file that only root reads. The builder logs
`cannot read /etc/homelab-builder/release` for such a file and leaves the gate open.

The next builder run closes the gate without asking Prometheus, then builds the deferred host
packages at the commit it chooses. To leave the override behind, remove it once the run has built
them:

```bash
sudo rm /etc/homelab-builder/release
```

A file that names an older commit, or no SHA at all, leaves the gate open. The builder logs
`rollout gate at <sha> closed` in `journalctl -u homelab-builder` when the gate closes. Shared
packages (`homelab-updater`, `homelab-tools`) never wait on the gate.

## Rolling a host back

The usual rollback is a revert on master. A version counts first-parent commits, so the
builder builds the reverted tree at a higher version, and each host installs it at its next
updater fire, a held host included.

To put one host on an older version at once, use the copy the pool keeps. The pool holds the
newest three versions of each package and every version from the last 14 days
(`hosts/lib/homelab_repo_sign.py:KEEP_VERSIONS`). For an older one, revert on master instead. On the
host, from a LAN session:

1. Stop updates, or the next fire reinstalls the newest version:

    ```bash
    sudo systemctl mask --now homelab-updater.timer
    ```

1. List the versions the repository serves, and install the one wanted. The package's `postinst`
   runs reconcile against the older version.

    ```bash
    apt-cache policy homelab-<host>
    sudo apt-get install --allow-downgrades homelab-<host>=<version>
    ```

1. Once master carries a fix, unmask the timer as *Stopping updates on one host* describes.

### When the builder's own package is broken

The builder builds `homelab-daniel-box`, which carries the builder, so a broken version can stop the
builds that would repair it. First put daniel-box back on the repository's previous version, by the
steps above. Without the mask in step 1, the updater installs the broken version again within minutes.

If that fails, build one package by hand (**operator-only**):

1. Set the hold: `sudo touch /etc/homelab-builder/hold`.
1. Check out the fix from master in a scratch directory.
1. As `homelab-builder`, render there with `/usr/lib/homelab/bin/uv run --frozen --python
   <host_python_version> python scripts/validate/host_packages.py render --tree . --out <out>`.
1. As `homelab-builder`, build inside `<out>/hosts/daniel-box` with `HOMELAB_VERSION=<version>
   /usr/lib/homelab/bin/nfpm package --config nfpm.yaml --packager deb --target <dir>/`.
   `<version>` must be higher than the broken published one, or the updater replaces your package. Use
   `0.<count>+g<first 12 characters of the SHA>`, where `git rev-list --count --first-parent HEAD`
   prints `<count>` in a checkout that holds the fix.
1. Install the file: `sudo apt install ./<file>.deb`.
1. Release the hold: `sudo rm /etc/homelab-builder/hold`.

## Rotating the archive key, or recovering from a revoked one

`Valid-Until` bounds how long a host accepts an old index signed by a working key. It does not
help once the key itself is revoked, because whoever holds the revoked key can sign a fresh
`Release`. A planned rotation follows the same steps, because every host must re-pin the new
key. Every step is **operator-only**, and each host step runs from a LAN session.

1. On each host, stop updates, so no host installs anything while it still trusts the old key:

    ```bash
    sudo systemctl mask --now homelab-updater.timer
    ```

    `HostUpdateStale` fires for each masked host once its limit passes, which is expected.

1. On daniel-box, set the builder hold (`sudo touch /etc/homelab-builder/hold`). Stop the
   builder's timer too: while the signer's home holds two keys every builder run fails, and each
   failure rings your phone:

    ```bash
    sudo systemctl mask --now homelab-builder.timer
    ```

    Then generate the replacement key in the signer's GnuPG home:

    ```bash
    sudo -u homelab-signer gpg --homedir /var/lib/homelab-signer/gnupg --batch \
      --pinentry-mode loopback --passphrase '' \
      --quick-generate-key "homelab archive signing key <homelab-archive@daniel-box>" \
      rsa4096 sign never
    ```

1. In a worktree, export the new key's public half over the committed keyring. Take its
   fingerprint from `--list-keys`.

    ```bash
    sudo -u homelab-signer gpg --homedir /var/lib/homelab-signer/gnupg \
      --export <new fpr> > hosts/keys/homelab-archive-keyring.gpg
    ```

    In the same commit, update the fingerprint pin, `ARCHIVE_FINGERPRINT` in
    `hosts/bootstrap-host.sh`.
    `tests/repo/docs/test_lan_facts_have_one_source.py::test_the_bootstrap_pin_is_the_committed_keyrings_key`
    fails until the two match. Copy the new private key into the break-glass kit, as
    [the break-glass doc](../recovery/break-glass.md) describes.

1. Delete the old key from the signer's home, because `builder-fingerprint` refuses a home that
   holds more than one key. Then stop the agent the commands started:

    ```bash
    sudo -u homelab-signer gpg --homedir /var/lib/homelab-signer/gnupg --batch --yes \
      --delete-secret-and-public-key <old fpr>
    sudo -u homelab-signer gpgconf --homedir /var/lib/homelab-signer/gnupg --kill gpg-agent
    ```

    Then start the builder's timer again. `HostPackageBuilderStalled` can post a warning when the
    timer was stopped for more than 40 minutes:

    ```bash
    sudo systemctl unmask homelab-builder.timer
    sudo systemctl start homelab-builder.timer
    ```

    Until the builder's next run rewrites `archive-key.fpr`, the signer has no key to sign with.
    A re-sign that falls due before then fails, and pages once with `sign`.

1. Merge the PR. A merge applies nothing under `hosts/`: the builder and the updater do.
1. Let the builder rewrite `/etc/homelab-builder/archive-key.fpr`. Its `ExecStartPre=+` script
   `builder-fingerprint` writes the file from the signer's GnuPG home on every run, so no
   other step is needed. A held builder still runs it. To write it now, run
   `sudo /usr/lib/homelab/builder-fingerprint`.
1. Release the builder hold (`sudo rm /etc/homelab-builder/hold`). The builder's keyring check
   now accepts the render, so the builder publishes a `homelab-updater` that ships the new
   keyring. The signer's recorded key no longer matches `archive-key.fpr`, so it re-signs the
   whole tree with the new key.
1. On each host, put the new keyring in place. Copy `hosts/bootstrap-host.sh` and
   `hosts/keys/homelab-archive-keyring.gpg` from the commit that carries the new pin into one
   directory, and run there:

    ```bash
    sudo ./bootstrap-host.sh <hostname> --until 2
    ```

    It checks the keyring against the pin and installs the keyring and the source, nothing else.
    Then resume updates and install the newest packages:

    ```bash
    sudo systemctl unmask homelab-updater.timer
    sudo systemctl start homelab-updater.timer
    sudo systemctl start homelab-updater.service
    ```

A host whose `HostUpdateStale` still fires after the last step has not recovered.

## Rebuilding a cluster node

`hosts/bootstrap-host.sh` puts a stock Ubuntu install back on the package path. Every step in
this section is **operator-only**. daniel-pi5's rebuild steps are not here: they are in
[Break Glass](../recovery/break-glass.md#scenario-total-loss-from-the-kit-alone).

### What the packages do not hold yet

`homelab-daniel-box` holds the server's whole host half. `homelab-daniel-server`
holds the agent's join rules, the Longhorn host prerequisites, the `multipathd` blacklist and
the static LAN address. The address pin takes effect at the next boot, so
*Rebuilding daniel-box* and *Rebuilding daniel-server* each reboot before k3s starts. Neither
package touches LVM. The Ubuntu installer creates each node's one volume, `ubuntu-vg/ubuntu-lv`,
and step 2 below grows it.
No other LVM volume exists on either node.

### Preparing the installer on either node

1. To set up the installer's inputs, set the hostname to the node's inventory name, because step
   1 refuses any other. Then install what the next step and step 2 read before any package
   exists. Ubuntu's own first updates hold the package locks on a new disk, so the commands wait for
   them, as the script does:

    ```bash
    cloud-init status --wait
    sudo apt-get -o DPkg::Lock::Timeout=3600 update
    sudo apt-get -o DPkg::Lock::Timeout=3600 install -y git gnupg curl
    ```

1. To give the root volume the whole disk, extend it. The Ubuntu installer creates the one LVM
   volume a node uses, `ubuntu-vg/ubuntu-lv`, and leaves it at about half the disk. Neither
   `bootstrap-host.sh` nor a package changes it, but the script's step 1 warns about a volume
   group with more than 10G unallocated. Skip this when `sudo vgs` shows no free space:

    ```bash
    sudo lvextend -l +100%FREE /dev/ubuntu-vg/ubuntu-lv
    sudo resize2fs /dev/ubuntu-vg/ubuntu-lv
    ```

1. Clone the repository from GitHub, or from the kit's repo bundle
   ([the break-glass doc](../recovery/break-glass.md), item 8). Copy the script and the keyring into one
   directory, because the script reads the keyring beside itself:

    ```bash
    git clone https://github.com/DanielH2018/server.git <clone>
    mkdir <dir>
    cp <clone>/hosts/bootstrap-host.sh <clone>/hosts/keys/homelab-archive-keyring.gpg <dir>/
    cd <dir>
    ```

1. To keep the node's existing age recipient, restore its key to `/etc/homelab/age.key` (root,
   mode 0600) before the first run. Otherwise step 3 creates a fresh key, and the host decrypts
   nothing until the key is a recipient. On daniel-server, follow *To replace it* in item 11 of
   [the kit](../recovery/break-glass.md). On daniel-box, follow *Re-keying a rebuilt daniel-box* in
   [the break-glass doc](../recovery/break-glass.md#re-keying-a-rebuilt-daniel-box), between
   the two script runs below.

### Rebuilding daniel-box

daniel-box serves the repository, so it builds its own packages from the clone.

1. Check that the wired network port has the name that `k3s_node_static_link` holds in
   `hosts/daniel-box/vars.yml`. The package pins the LAN address to that name, and new hardware
   can name its port differently:

    ```bash
    ip -br link
    ```

    If the name differs, change every place that names daniel-box's port in one PR. To list them,
    run this in `<clone>`. Some matches are only sample data in tests:

    ```bash
    git grep -nw eno1 -- hosts k8s
    ```

    These must change together:

    - `k3s_node_static_link` in `hosts/daniel-box/vars.yml`;
    - the name in two tests that fail otherwise,
      `hosts/lib/tests/host_baselines/test_box_k3s_host_half.py` and
      `hosts/tests/host_config/test_netplan_static_address.py`;
    - the wired-link alerts, which name the link in `k8s/roles/observability/files/rules/host-checks.yaml`.
      `uv run python scripts/validate/alert_rules.py` fails a rule that names another device;
    - the alerts' test cases in `k8s/roles/observability/tests/rules/host-checks.test.yaml`, which
      you edit by hand.

    `hosts/daniel-box/network/50-homelab-eno1.link` turns flow control off for the old network
    card, which it matches by PCI path. Compare that path with the new port's too.

    Merge the PR and pull the merge into `<clone>` before you go on. The script builds the package
    from a green commit of master, so an uncommitted edit does not count.

1. Install the k3s binary. The installer neither enables nor starts the unit:

    ```bash
    sudo ./bootstrap-host.sh daniel-box --until 4 --local-build <clone>
    ```

1. On a new cluster, skip this step, because k3s mints its own token at the first start and
   writes it over this file. **To restore etcd**, which only a surviving daniel-server calls for, put
   the server token in place, from
   [the break-glass doc](../recovery/break-glass.md), item 2. Package files do not hold it.
   [The etcd restore doc](../recovery/k3s-etcd-restore.md) says why it must survive, and its
   restore commands hand the value to k3s:

    ```bash
    sudo install -D -m 0600 <token copy> /var/lib/rancher/k3s/server/token
    ```

1. Run the script to the end. `<clone>` must be a clone whose `HEAD` is a green first-parent
   commit of master:

    ```bash
    sudo ./bootstrap-host.sh daniel-box --local-build <clone>
    ```

1. Restore the archive signing key, which needs the `homelab-signer` user the package declares.
   Until the import, each builder run refuses with `reason="keyring"`, which is the intended
   state for a builder with no key. The next builder run writes
   `/etc/homelab-builder/archive-key.fpr`.

    ```bash
    sudo -u homelab-signer gpg --homedir /var/lib/homelab-signer/gnupg --batch --import <key copy>
    sudo -u homelab-signer gpgconf --homedir /var/lib/homelab-signer/gnupg --kill gpg-agent
    ```

1. To bring up the static LAN address, reboot before anything starts k3s. The package's netplan
   pin activates only at boot, and k3s binds etcd's listener to `server_ip`, which the package sets
   as [`node-ip`](https://docs.k3s.io/cli/server#k3s-server-cli-help). Without the address, k3s exits and
   restarts every few seconds. That kept the cluster down for about 70 hours in
   [#3882](https://github.com/DanielH2018/server/issues/3882). `k3s.service` is not enabled at
   this point, so the reboot does not start it:

    ```bash
    sudo reboot
    ```

    Reconnect at `server_ip` from `hosts/daniel-box/vars.yml`, then check two things:

    - the first read shows `server_ip` on the wired port. If it does not, do not start k3s.
      Compare the port's name with `k3s_node_static_link` again;
    - the second prints `rendered`. The reboot empties `/run`, where `homelab-secrets` writes the
      file that an etcd restore reads. If it prints nothing, read
      `journalctl -u homelab-secrets.service`.

    ```bash
    ip -4 addr show <k3s_node_static_link>
    sudo test -s /etc/rancher/k3s/etcd-s3.env && echo rendered
    ```

1. When daniel-server survives, restore etcd now, while k3s is still stopped, because the snapshot
   names the volume copies on its disk
   ([the break-glass scenario](../recovery/break-glass.md#scenario-daniel-box-is-dead-daniel-server-survives)
   has the order). When both nodes are gone, skip this step. A new disk holds no local
   snapshot, so the restore reads R2. `homelab-secrets` renders
   `/etc/rancher/k3s/etcd-s3.env` from the host's secrets, and the package links it there. Follow
   *Restoring* in [the etcd restore doc](../recovery/k3s-etcd-restore.md), which also reads the config the
   package installed.
1. **On a new cluster only**, move the CoreDNS marker aside before the first start. The package
   ships `/var/lib/rancher/k3s/server/manifests/coredns.yaml.skip`, and k3s never applies its
   bundled CoreDNS while that file exists. Flux's `source-controller` resolves GHCR through cluster
   DNS, so a first start with the marker leaves no CoreDNS, and Flux cannot fetch the `coredns` tag
   that replaces it. A cluster restored from etcd already holds the CoreDNS objects, so skip this
   step there:

    ```bash
    sudo mv /var/lib/rancher/k3s/server/manifests/coredns.yaml.skip /root/coredns.yaml.skip
    ```

1. Start k3s. No package enable link names `k3s.service`, and reconcile never starts a `windowed`
   unit, so this hand command is the only start on the package path. A link would start k3s at any
   reboot before the restores above, and this command also writes the link every later boot reads:

    ```bash
    sudo systemctl enable --now k3s.service
    sudo k3s kubectl wait --for=condition=Ready node/daniel-box --timeout=300s
    sudo systemctl start homelab-k3s-kubeconfig.service
    ```

1. **On a new cluster only**, put the marker back once k3s has created CoreDNS. The marker then
   releases CoreDNS to Flux's `coredns` tag, and `dpkg --verify` reads the package whole again:

    ```bash
    sudo k3s kubectl -n kube-system wait --for=create deployment/coredns --timeout=300s
    sudo mv /root/coredns.yaml.skip /var/lib/rancher/k3s/server/manifests/coredns.yaml.skip
    sudo dpkg --verify homelab-daniel-box
    ```

1. **On a new cluster only**, save the new server token before any agent joins. The token from
   the old cluster no longer joins an agent, because it names the old cluster's CA. Read the new
   one in your own terminal and save it in the password manager as item 2 of
   [the break-glass doc](../recovery/break-glass.md):

    ```bash
    sudo cat /var/lib/rancher/k3s/server/token
    ```

    Keep the old entry too, as long as you might restore one of the old cluster's snapshots. Then
    record the new token's hash by *Baseline the drift stamp* in
    [the etcd restore doc](../recovery/k3s-etcd-restore.md#baseline-the-drift-stamp-when-you-take-the-copy).

1. Check that the server came up with the flags the package's
   `/etc/rancher/k3s/config.yaml.d/50-homelab.yaml` sets. Each read has one expected answer:
    - the first prints daniel-box's `server_ip` from `hosts/daniel-box/vars.yml`.
      Any other address means k3s picked a second NIC, and every pod would dial the
      apiserver on it;
    - the second prints `etcd`. Without it, `cluster-init` did not take and k3s runs on SQLite;
    - the third prints nothing. A bundled Traefik, `svclb` or local-path pod means the `disable`
      list did not take;
    - the fourth prints `Encryption Status: Enabled`. Right after a start the supervisor can
      refuse with `secret-encrypt error ID 21789`, so repeat the read until it answers.

    ```bash
    sudo k3s kubectl get node daniel-box -o jsonpath='{.status.addresses[?(@.type=="InternalIP")].address}'
    sudo test -d /var/lib/rancher/k3s/server/db/etcd && echo etcd
    sudo k3s kubectl -n kube-system get pods -o name | grep -E 'traefik|svclb|local-path-provisioner'
    sudo k3s secrets-encrypt status
    ```

    When the status's stage is not `reencrypt_finished`, Secrets written before the flag are still
    plaintext in etcd. Rotate the key, which re-encrypts every Secret. On k3s v1.30 and later,
    `rotate-keys` is the whole procedure, and bare `reencrypt` is invalid from the `start` stage:

    ```bash
    sudo k3s secrets-encrypt rotate-keys
    ```

    `rotate-keys` returns once k3s accepts the request, and the re-encryption runs in the
    background. Wait until the stage reads `reencrypt_finished`. The old role allowed five minutes:

    ```bash
    until sudo k3s secrets-encrypt status | grep -q reencrypt_finished; do sleep 10; done
    ```

    Restart k3s only after that wait returns, because a restart during the rotation strands it
    part-done:

    ```bash
    sudo systemctl restart k3s.service
    ```

1. Bring up Flux:
    - **On a new cluster**, follow [Bootstrapping Flux on a rebuilt
      cluster](flux-deploy-plane.md#bootstrapping-flux-on-a-rebuilt-cluster). The steps above stand
      in for that section's first command, which installs k3s. This page restates none of its
      steps.
    - **Then, on a new cluster only, refresh `k3s_readonly_token`.** A new cluster issues a new token
      for the read-only ServiceAccount, so the SOPS value belongs to the old cluster. Until this step
      lands, `kubectl` and the backup-health reader get 401. Once Flux has applied `cluster-base`, follow [the token's entry](secret-rotation.md) from
      reading the recreated value onward, skipping the deletion (**operator-only**). Reconcile then
      rewrites `~/.kube/config`.
    - **On a cluster restored from etcd**, the snapshot already holds `sops-age` and the Flux
      objects, so skip the bootstrap and read the Kustomization. Nobody creates
      `homelab-cluster-vars` by hand. When the Kustomization does not read Ready, replace `sops-age`
      with the current cluster key ([the break-glass doc](../recovery/break-glass.md), item 10).

    ```bash
    sudo k3s kubectl -n flux-system get kustomization cluster-vars
    ```

1. As the operator, apply the dotfiles. They install the per-user uv, `prek` and the pinned Python,
   which the host's `uv` units read because they run with `--no-python-downloads`. The chezmoi
   binary comes from `homelab-tools`, and the `homelab-daniel-box` package depends on the distro
   packages the dotfiles scripts want. The role's own record says the prompt flags did not stop
   `init` prompting on chezmoi v2.71.1, so run this from a terminal and answer `work = false`,
   `agent = false` and `profile = server` if it asks:

    ```bash
    /usr/lib/homelab/bin/chezmoi init --apply --promptBool work=false,agent=false \
        --promptString profile=server DanielH2018/dotfiles
    ~/.local/bin/uv python list --only-installed
    ```

1. To let `await_ci.py`'s CI wait and `renovate_agent` read an authenticated token, log in to GitHub,
   then apply the dotfiles once more. The `.gitconfig` template selects the `gh` credential helper
   only when `gh` is on PATH as chezmoi renders it, and a host whose first apply ran before `gh` was
   there holds the fallback:

    ```bash
    gh auth login
    /usr/lib/homelab/bin/chezmoi apply
    ```

1. To commit from the host, clone the repo and install its git hooks. No package or role runs this:

    ```bash
    git clone https://github.com/DanielH2018/server.git ~/server
    cd ~/server
    ~/.local/bin/prek install
    ```

1. Unless the old disk survived, replace this host's machine key by the *machine keys* entry of
   [the secret rotation page](secret-rotation.md#assisted-app-issued-regenerate-in-the-app-then-update-sops).
   Its public half is `ssh_machine_key` in `hosts/daniel-box/vars.yml`. Until the new one is
   merged and installed, the other hosts refuse this one, so the copy jobs and the fan-out between
   the servers fail.

1. Log the `claude` user in and register its new signing key, by the same step of
   [Rebuilding daniel-server](#rebuilding-daniel-server). On daniel-box that user also has a new key
   for its logins to daniel-server. Commit the public half of the key that
   `claude_agent_ssh_key_path` names as `claude_agent_peer_public_key` in
   `hosts/components/claude-code/component.yml`.

### Rebuilding daniel-server

daniel-server installs from daniel-box's repository, so daniel-box and the repository must be up.

1. Check the address and the wired port's name, which a new machine or network card changes:

    ```bash
    hostname -I
    ip -br link
    ```

    The addresses must include `server_ip` from `hosts/daniel-server/vars.yml`. daniel-box opens
    the repository's port only to the hosts' own addresses, so from any other the script fails
    with `apt-get update of the homelab source failed`. If it differs, correct the router's DHCP
    reservation and reboot.

    The port must have the name `k3s_node_static_link` holds in the same file. If it differs,
    change every place that names the old port in one PR, which `git grep -nw enp88s0 -- hosts k8s`
    lists:

    - `k3s_node_static_link` in `hosts/daniel-server/vars.yml`;
    - `hosts/daniel-server/network/50-homelab-enp88s0.link`, its name and its entry in
      `hosts/daniel-server/package.yml`. The file matches the card by PCI path, so compare that
      path too;
    - `hosts/tests/k3s/test_k3s_agent_component.py`, which fails otherwise;
    - the wired-link alerts in `k8s/roles/observability/files/rules/host-checks.yaml`, which name the
      link, and their test cases in `k8s/roles/observability/tests/rules/host-checks.test.yaml`.

    Merge the PR, and wait until `uv run python scripts/diagnostics/probe.py builder` lists a
    `homelab-daniel-server` version built from the merge, before you run the script.

1. Run the script. It asks for the cluster's join token and does not show it. The token is in
   [the break-glass doc](../recovery/break-glass.md), item 2. On a new cluster, use the token you
   saved from that cluster in *Rebuilding daniel-box*, not an older entry. The installer writes the
   token and daniel-box's address to the agent's env file,
   `/etc/systemd/system/k3s-agent.service.env`. A rerun that finds the pinned k3s installed asks for
   nothing and never rewrites that file.

    ```bash
    sudo ./bootstrap-host.sh daniel-server
    ```

1. Reboot before the agent starts. The reboot brings up the static LAN address. The package's
   netplan pin activates only at boot, and the agent's `node-ip` is `server_ip`, so an agent
   started on a DHCP address it does not hold fails to join.

    ```bash
    sudo reboot
    ```

1. Delete the cluster's old entry for daniel-server **only if both conditions hold**:
    - The disk was replaced. **If daniel-server's disk survived, never run this delete**, because
      Longhorn's records tie the volume copies on that disk to this node.
    - The old entry still exists. On daniel-box, this read prints the entry, or `NotFound` when
      there is nothing to delete:

        ```bash
        sudo k3s kubectl get node daniel-server
        ```

    When both hold, delete the entry on daniel-box, before the agent starts:

    ```bash
    sudo k3s kubectl delete node daniel-server
    ```

    The node's password was on the old disk, and the cluster keeps a hash of it. k3s requires the
    same password from a node that returns under the same name, and deleting the node also deletes
    the hash ([k3s's page on node passwords](https://docs.k3s.io/architecture#node-password-secrets)).
    Nobody has rebuilt a node here, so the refused join is inferred from that page, not seen.

1. Check that the node holds `server_ip` on `k3s_node_static_link`, which
   `hosts/daniel-server/vars.yml` names. Then start the agent, for the same
   reason as on daniel-box, and read the node from daniel-box:

    ```bash
    ip -4 addr show <k3s_node_static_link>
    sudo systemctl enable --now k3s-agent.service
    ```

    ```bash
    sudo k3s kubectl wait --for=condition=Ready node/daniel-server --timeout=300s
    ```

1. From daniel-box, read the node's registration and its Longhorn node. Longhorn must be up, so
   on a new cluster this step waits for the `longhorn` tag in [Bootstrapping Flux on a rebuilt
   cluster](flux-deploy-plane.md#bootstrapping-flux-on-a-rebuilt-cluster). The first read prints
   daniel-server's `server_ip`. The last prints `true`, Longhorn's default, which lets the node
   hold replicas again:

    ```bash
    sudo k3s kubectl get node daniel-server -o jsonpath='{.status.addresses[?(@.type=="InternalIP")].address}'
    sudo k3s kubectl -n longhorn-system wait --for=create nodes.longhorn.io/daniel-server --timeout=120s
    sudo k3s kubectl -n longhorn-system get nodes.longhorn.io daniel-server -o jsonpath='{.spec.allowScheduling}'
    ```

    When the last read prints `false`, re-enable scheduling, or Longhorn rebuilds no replica on
    the node:

    ```bash
    sudo k3s kubectl -n longhorn-system patch nodes.longhorn.io daniel-server --type=merge \
        -p '{"spec":{"allowScheduling":true}}'
    ```

1. From daniel-box, check the node's pod range. It must print `10.42.1.0/24`, because
   `k3s_cni0_gateways` and `k3s_flannel_node_ips` in `k8s/vars.yml` name daniel-server's addresses
   in that range. The cluster gives each node a range out of
   [`cluster-cidr`](https://docs.k3s.io/cli/server#networking) when it registers, so a node that
   was deleted and rejoined can get another one:

    ```bash
    sudo k3s kubectl get node daniel-server -o jsonpath='{.spec.podCIDR}'
    ```

    If it prints another range, the network policies and routes that name those addresses do not
    admit daniel-server. List the addresses with `git grep -nF '10.42.1.' k8s` in a clone, and
    change the ones that name the node through a merged PR.

1. From daniel-box, check that Longhorn accepts the disk. `allowScheduling` above is only a
   setting, and it can read `true` while Longhorn refuses the disk. This read is Longhorn's own
   status, and its line must start with `/var/lib/longhorn/ True`. Repeat it until it prints a line,
   because Longhorn fills the status in after the node joins:

    ```bash
    sudo k3s kubectl -n longhorn-system get nodes.longhorn.io daniel-server \
        -o jsonpath='{range .status.diskStatus.*}{.diskPath}{" "}{.conditions[?(@.type=="Ready")].status}{" "}{.conditions[?(@.type=="Ready")].message}{"\n"}{end}'
    ```

    If a replaced disk stays `False` and the message names a disk UUID, Longhorn still holds the
    old disk's ID. That can happen even after the delete above, because Longhorn refuses to drop
    its own record of a node that has replicas. Remove the old disk from the node and add it back,
    by [Longhorn's page for a replaced node that reuses its name](https://longhorn.io/docs/1.13.1/maintenance/maintenance/#reusing-the-node-name).
    Longhorn refuses the removal until scheduling is off for that disk and no replica is recorded
    on it. Those replicas died with the old disk, so they cannot be evicted and must be deleted.
    Never do this to a disk that survived.

1. As the operator, apply the dotfiles. They install the per-user uv, `prek` and the pinned Python,
   which the host's `uv` units read because they run with `--no-python-downloads`. The chezmoi
   binary comes from `homelab-tools`:

    ```bash
    /usr/lib/homelab/bin/chezmoi init --apply --promptBool work=false,agent=false \
        --promptString profile=server DanielH2018/dotfiles
    ~/.local/bin/uv python list --only-installed
    ```

1. To push from the host, log in to GitHub, then apply the dotfiles once more, for the reason
   daniel-box's step gives:

    ```bash
    gh auth login
    /usr/lib/homelab/bin/chezmoi apply
    ```

1. To commit from the host, clone the repo and install its git hooks. No package or role runs this:

    ```bash
    git clone https://github.com/DanielH2018/server.git ~/server
    cd ~/server
    ~/.local/bin/prek install
    ```

1. Unless the old disk survived, replace this host's machine key by the *machine keys* entry of
   [the secret rotation page](secret-rotation.md#assisted-app-issued-regenerate-in-the-app-then-update-sops).
   Its public half is `ssh_machine_key` in `hosts/daniel-server/vars.yml`. Until the new one is
   merged and installed, the other hosts refuse this one, so the copy jobs and the fan-out between
   the servers fail.

1. Log the `claude` user in, and register its new signing key. A rebuilt host holds neither, and
   `fanout.py place launch` refuses a host whose key is not registered. Open a shell as `claude`,
   start `claude`, run `/login`, then exit:

    ```bash
    sudo machinectl shell claude@ /bin/bash -l
    claude
    ```

    Then print the public key, and add it to the agent's GitHub account as a Signing Key:

    ```bash
    sudo cat /var/lib/claude/.ssh/git_signing_ed25519.pub
    ```

    The same two steps are part of
    [bringing a peer up](../claude/sessions/claude-agent-user.md#the-fan-out-agent-on-daniel-server).

The agent keeps the server token, because k3s documents no switch to an agent-scoped token for an
agent that has already joined.

### Rebuilding with GitHub or GHCR unreachable

To rebuild without GitHub or GHCR, take every fetch from the break-glass kit:

- Clone from the kit's repo bundle: `git clone <bundle> <clone>`.
- Add `--offline <kit-dir>` to each `bootstrap-host.sh` run. The script checks each file against
  the pin the download path checks, and it refuses on a missing file or a mismatch, naming the
  file. [The break-glass doc](../recovery/break-glass.md), item 8, lists the directory's files. The script
  also skips both GitHub reads, so it prints that the clone is unchecked.
- For the Flux images and the cluster artifact, follow *Scenario: GitHub, GHCR or Sigstore is
  unreachable* in [the break-glass doc](../recovery/break-glass.md).

### The guest drill

The guest drill proves daniel-box's procedure above on production hardware. It passed on
2026-11-12 (run `20261112T165424Z`). The guest starts behind the staging network's egress fence, and
the drill checks the fence before it copies anything in. Three deviations from a real rebuild go in
before the install, and each dies with the guest:

- `/etc/rancher/k3s/config.yaml.d/90-drill.yaml` sets `node-ip` and `advertise-address` to the
  guest's own address, because a fenced guest must never hold `server_ip`. It also sets
  `etcd-s3: false`.
- A mask covers every timer, service and socket the packages ship, less the ones the install needs.
- One `ufw allow` rule admits ssh from the staging bridge, because the SSH limit rule would reject
  the orchestrator's polling. It carries no `homelab:` comment, so the UFW arm leaves it alone.

The drill never applies production's `prod` artifact. That would write to the ACME resolver, the
backup buckets, Healthchecks.io and Discord with real credentials.

To run it, use a checkout on daniel-server whose `HEAD` is a green first-parent commit of master,
with its environment built by `uv run python --version`. Then run, as root on daniel-server:

```bash
sudo /usr/lib/homelab/etcd-drill-prepare
sudo /usr/lib/homelab/etcd-restore-drill-vm --rehearse-bootstrap --repo <checkout>
```

The orchestrator renders daniel-box's packages from the checkout to learn which units to mask, and
the guest clones GitHub at that checkout's `HEAD`. The run's directory under
`/var/log/etcd-restore-drill/` holds each step's output, `masks.txt`, `bootstrap-verdict.txt` and
`bootstrap-state.txt`. The run writes no stamp and no textfile verdict, and its syslog tag is
`etcd-drill-bootstrap-drill`.

- **What it runs.** A transient guest on the `staging` network plays daniel-box, with the clone
  fetched from GitHub. The drill skips the token and key restores, so the guest holds no production
  credential. The guest is renamed `daniel-box` first, because step 1 refuses any other name.
  It also waits for cloud-init and stops the apt-daily jobs, because step 5's install does not
  wait for the `dpkg` lock. The
  deviations go in before the install, and k3s starts by hand:
    1. `bootstrap-host.sh daniel-box --until 4 --local-build <clone>`;
    1. the three guest-local deviations. The masks live under `/run/systemd/system`, and
       `coredns-host.service` stays unmasked, because step 6 refuses to stop systemd-resolved
       until it answers on 127.0.0.1;
    1. `bootstrap-host.sh daniel-box --local-build <clone>`;
    1. the new-cluster start: the guest moves the CoreDNS marker aside, runs
       `systemctl enable --now k3s.service`, waits for k3s to create Deployment `coredns`, then puts
       the marker back. The guest masks `homelab-k3s-kubeconfig.service`, so the drill skips its
       start.
- **What passes.** The guest has `homelab-tools`, `homelab-updater` and `homelab-daniel-box`
  installed, and `k3s.service` is the only k3s unit. `k3s kubectl get node daniel-box` reads
  Ready, and Deployment `coredns` reads Available. The four server reads above answer as
  expected, except that the InternalIP must be the guest's own address, which its `node-ip`
  deviation pins. The CoreDNS marker is back in place, and `ufw` is active.
  `bootstrap-verdict.txt` holds one line per read. The orchestrator polls that check over fresh
  ssh sessions. The rotation stage is printed but not judged, because a new cluster stays at
  `start` until `rotate-keys` runs.
- **Blast radius.** The drill creates one transient domain and its disk on daniel-server, and it
  takes CPU and memory from the agent node for one run. It uses the existing `staging` network and
  its fence. Every service keeps serving, because the guest reaches no LAN address. The rollback
  is the drill's own teardown.

## Adding a host

Steps 1 and 3 to 5 go in the host's first PR, and step 7 is a second PR. A host on another
architecture first needs `homelab-tools` built for it, and `bootstrap-host.sh` pins amd64 and
arm64 only. Before step 2, set a password on the machine at its console, copy your login key to it
with `ssh-copy-id ubuntu@<address>`, and sign in with that key. The user must be `ubuntu`, and a
clone of the repo must sit at `/home/ubuntu/server`, because units and scripts name both.
The `arm64` build ships only the tools daniel-pi0's packages name. To give a second
`arm64` host another tool, add the tool to `tools_on` in
`hosts/packages/homelab-tools/package.yml`.

1. Add `hosts/<host>/package.yml`. The renderer writes the host's `nfpm.yaml` from this file, so
   no spec is written by hand. Add a `units:` entry only for a unit that a process other than
   reconcile restarts, such as `{policy: windowed}`.

    ```yaml
    description: <host>'s homelab host package
    components: [reconcile]
    maintainer_scripts: [preinst, postinst, prerm]
    enable:
      homelab-updater.timer: timers.target
    ```

    In the same step, name the host in two more places. The renderer reads the inventory, and
    `bootstrap-host.sh` refuses a host that `HOSTS` does not list:

    - copy `hosts/_example/vars.yml` to `hosts/<host>/vars.yml`, which makes it an
      inventory host;
    - add the host to `HOSTS` in `hosts/bootstrap-host.sh`.

1. **Operator-only:** create the age key and read its public key. Run the script from the PR
   branch's copy, with the keyring beside it, as *Preparing the installer on either node* describes:

    ```bash
    sudo ./bootstrap-host.sh <host> --until 3
    ```

1. In `secrets/.sops.yaml`, add the printed key under `keys:`, as `<host>: <public key>`. The
   operator approves each change to that file.
1. **Operator-only**, when the tree names a secret for the host: add the host's key to that secret's
   file, and commit the file. To list the files, run
   `uv run python scripts/secrets_mgmt/secret.py check`, which names each one that lacks a reader's
   key. A host whose tree names no secret skips this step.

    ```bash
    cd /home/ubuntu/server/secrets && sops rotate -i --add-age <host key> values/<name>.sops.env
    ```

1. Add the host to every other set that names hosts:
    - `NAMED` in `scripts/validate/validate_lib/package_roots.py`, as `homelab-<host>`, which both
      `host_packages` scans read;
    - `NEVER_CANARY` in `hosts/lib/builder_rollout_gate.py`. This PR changes both
      `hosts/<host>` and `hosts/daniel-box`. Neither is a canary, so the builder publishes both
      packages together, and step 6 waits for daniel-box to install the rule below. Step 7
      decides whether the host becomes a canary;
    - an `apt-repo-<host>` rule under `ufw:` in `hosts/components/builder/component.yml`, or
      daniel-box's firewall refuses the host's `apt-get update` in step 6;
    - an `observability_expected_hosts` entry, described below, because the `validate-alert-rules`
      hook fails an inventory host without one. The same hook names every host-plane rule whose
      matchers must take the new host.

    `secret.py check` finds the host from `hosts/<host>/package.yml`, so it takes no edit.

    A host outside the cluster also needs its metrics to reach Prometheus, because the updater's
    series are textfile metrics:

    - ship a node exporter, as `hosts/components/pi-node-exporter/` does for daniel-pi0;
    - add a scrape job like `node-pi` to
      `k8s/roles/observability/templates/config/prometheus.yml.j2`, with `origin: <host>`;
    - add `<host>: {job: <scrape job>, limit_seconds: <seconds>}` to `observability_expected_hosts` in
      `k8s/roles/observability/defaults/main.yml`, with the limit above the host's longest
      updater gap;
    - run `uv run python scripts/validate/alert_rules.py` and edit each rule it names. Name the
      scrape job `node-<name>`, so the rules that select `node.*` take the host with no edit.

    A new cluster node needs a k3s mode in `hosts/bootstrap-host.sh`. Leave it out of
    `NODES` in `hosts/lib/k3s_gates.py` unless it holds Longhorn replicas or runs the control
    plane, because a listed node that is down holds back every k3s upgrade and restart.
    `K8sOtherNodeNotReady` reports the node instead. A second or later agent also needs:

    - its `server_ip` appended to `k3s_agent_node_ips` in `k8s/vars.yml`, and a pair of
      `k3s-join-*` rules in `hosts/components/k3s-server/component.yml` that read it;
    - an `8472/udp` rule in its own package and in every other agent's, because flannel sends pod
      traffic between two agents directly. These rules and the join rules carry `keep: true`, so
      the address must be final before the merge;
    - a `10250/tcp` rule in its own package from each agent that can run metrics-server, as
      daniel-pi5 has from daniel-server;
    - beside each of these rules, one for the peer's `k3s_node_wifi_standby_address`, with a `when:`
      that drops it while the peer declares none;
    - every taint it joins with in `k3s_agent_node_taints`. kubelet applies a taint only when the
      node first registers.

    A node whose taint keeps the node-exporter DaemonSet off it ships its own exporter and takes
    the four metrics steps above, as daniel-pi5 does. Any other node needs only the last two, with
    job `node`: every host
    whose package enables `homelab-updater.timer` needs an `observability_expected_hosts` entry,
    and the `validate-alert-rules` hook fails a host that has none.

1. **Operator-only**, after the merge: once the builder has published `homelab-<host>` and
   `homelab_host_applied_info{host="daniel-box"}` names the merge commit or a descendant, run
   the script to the end. daniel-box's firewall then holds the rule. To confirm the rule, check
   on daniel-box that the host's `server_ip` appears on port 8791:

    ```bash
    sudo ufw status | grep 8791
    ```

    ```bash
    sudo ./bootstrap-host.sh <host>
    ```

    On a cluster node the script asks for the join token and leaves `k3s-agent.service` stopped.
    Finish with the steps of
    [rebuilding daniel-pi5](../recovery/break-glass.md#scenario-daniel-pi5-must-be-rebuilt-from-a-blank-sd-card)
    from the reboot on.

1. Once Prometheus reports `homelab_host_applied_info` for the host, decide whether it should
   be a canary. To make it one, open a second PR that moves it from `NEVER_CANARY` into
   `CANARY_ORDER`, after daniel-server. A host that applies more slowly than daniel-server
   stays in `NEVER_CANARY`, because a canary holds every other host's package until it
   reports. daniel-box runs the builder, the signer and the repository, so it is never a
   canary: a package that breaks daniel-box can stop the publish of its own fix.

`hosts/lib/tests/host_lib/test_host_census.py` fails when a directory under `hosts/` is missing from `NAMED`,
from both `CANARY_ORDER` and `NEVER_CANARY`, or from `HOSTS`, or has no key in `secrets/.sops.yaml`. It names the set. The `host_packages`
job builds a fixture host from step 1's file list, so the YAML block above stays one that renders.

## Upgrading a host's Ubuntu release

[Upgrading Ubuntu](../recovery/upgrades/ubuntu-upgrade.md) has the steps.

## AppArmor on a k3s node

The `k3s-apparmor` component edits one line of `/etc/apparmor.d/runc` on every k3s node. The
edit widens the profile's attachment to `/var/lib/rancher/k3s/data/*/bin/runc`, so k3s's runc
runs under the label `runc`. A node on Ubuntu 26.04 needs that. Without it, every container
carries a stacked label: processes inside one container cannot signal each other, and the
host's profiles confine container binaries (issue [9833]).

**The label has to be `runc`.** containerd's container profile takes a signal only from
`unconfined`, `runc`, `crun` and containerd's own label. A profile with another name makes
containers that cannot be stopped.

**Reading the state.** The AppArmor step of
[Upgrading Ubuntu](../recovery/upgrades/ubuntu-upgrade.md) is the test.
`ps -eo label=,pid=,comm= | grep '//&'` prints each process with a stacked label. A denied signal
with `comm="runc"` in `/var/log/audit/audit.log` is a container that cannot be stopped. A
container started under the stacked label keeps it until its pod restarts. `journalctl -k`
shows no denial, because auditd takes them.

**Do not set `kernel.apparmor_restrict_unprivileged_unconfined = 0`.** It removes the
restriction for every process on the host, where the edit removes it for one binary. Do not run
pods with `appArmorProfile: Unconfined` either, which removes the confinement from the
workload.

`/etc/apparmor.d/runc` is a conffile and keeps the edit, so a later `apparmor` package's change
to that file does not arrive on its own.

**The `who` profile.** 26.04's `/etc/apparmor.d/who` confines the host's own `who` and
includes no name-service abstraction. Each `who` run therefore logged a denial for
`/etc/passwd` and `/etc/nsswitch.conf`, about once a minute on both nodes (issue [9835]).
The `host-hardening` component ships `/etc/apparmor.d/local/who` with
`include <abstractions/nameservice>` on every host and reloads `apparmor.service` when the file
changes. Those lines would otherwise inflate the denial count the upgrade procedure reads.
`needrestart` runs `who` at package installs.

[9833]: https://github.com/DanielH2018/server/issues/9833
[9835]: https://github.com/DanielH2018/server/issues/9835


## The signer's page

`homelab-repo-sign.service` pages once per new failure through
`homelab-alert@homelab-repo-sign.service`. A failure other than a refusal runs again after a
minute, and pages only when that run fails too. A repeat of the same failure exits 0, so the page does not
repeat every minute. Read `journalctl -u homelab-repo-sign` for the reason:

- **`refused staged/`.** A staged entry broke the refusal rule. It was a package not named
  `homelab-*`, a version that names a commit other than `staged/chosen`'s, a stray file, a
  symlink, or a malformed `chosen`. The signer published nothing, emptied `staged/`, and kept
  the set under `/var/lib/homelab-signer/refused/<UTC time>/`. Treat it as a builder defect,
  or as a render that tried to get something signed. Read the refused set and the builder's
  journal for that run before anything else. Once master carries the fix, reset the builder's
  published record, below, so the builder rebuilds the refused packages.
- **`key`.** `/etc/homelab-builder/archive-key.fpr` is missing or malformed. The next builder
  run rewrites it, or run `sudo /usr/lib/homelab/builder-fingerprint`.
- **`sign`.** `gpg` could not sign with the key `archive-key.fpr` names, usually because the
  signer's home no longer holds it. Compare `sudo -u homelab-signer gpg --homedir
  /var/lib/homelab-signer/gnupg --list-keys` with the file. The break-glass doc restores the
  key.
- **`index`.** `apt-ftparchive` failed. The journal line carries its stderr.
- **`io`.** A filesystem error, or a tool that would not start. The journal line names the
  path or the tool.
- **`staged`.** `/var/lib/homelab-builder/staged` is not a plain directory, for example a
  symlink. The signer touched nothing. Read `ls -la /var/lib/homelab-builder` and the
  builder's journal. Then run `sudo rm /var/lib/homelab-builder/staged` and `sudo systemctl
  start homelab-builder.service`, whose `systemd-tmpfiles` step creates the directory again.

A signer failure other than a refusal keeps `staged/`, and the next successful builder run
starts the signer again. A publish that fails before its index goes live removes the pool
files it had added, so no later re-sign indexes them. A failure after the index goes live,
such as a full disk while writing the metric, keeps them, because the live index lists them.

## The builder's pages

The builder pages once per new failure through `homelab-alert@homelab-builder.service`, after a
second run a minute later fails too.
`HostPackageBuilderStalled`, a rule in observability's `bridge-exporter.yaml`, pages on a
condition that persists, in two cases:

- the builder's last good fetch of master is older than 30 minutes, or its series is absent.
  That covers a dead `homelab-builder.timer`, a missing token and a fetch that keeps failing;
- a commit of master has waited more than 7200 seconds to be built. The builder runs and
  exits 0 in each of these cases,
  so only the alert reports them.

The alert's summary names the case from the `reason` and `sha` labels of
`homelab_builder_unbuilt_since_timestamp_seconds`. The alert stays silent
while daniel-box's node exporter is down, because Scrape Targets pages that instead. Every procedure below that
edits the builder's state stops its timer first, so no run overwrites the edit:

```bash
sudo systemctl stop homelab-builder.timer
systemctl is-active homelab-builder.service   # repeat until it prints inactive
```

Start the timer again with `sudo systemctl start homelab-builder.timer`.

### `reason="ancestry"`: master was rewritten

The fetched tip does not descend by first parent from `last_built`, so the builder builds
nothing. Once the rewrite is understood and accepted, drop `last_built`, so the next run walks
from the new tip. The edit keeps the file's owner:

```bash
sudo python3 -c 'import json, pathlib; p = pathlib.Path("/var/lib/homelab-builder/state.json"); s = json.loads(p.read_text()); s.pop("last_built", None); s.pop("failure", None); p.write_text(json.dumps(s, indent=2, sort_keys=True))'
```

The next run builds the newest green commit within the walk bound. A version counts the
chosen commit's first-parent commits. A rewrite that shortened master therefore publishes
versions lower than the ones hosts hold, and hosts keep the newer ones until master's count
passes them. Compare `git rev-list --count --first-parent origin/master` with the published
versions before you start the timer.

### Resetting the published record after a signer refusal

The builder records each package's render under `/var/lib/homelab-builder/published/` when it
stages the package, before the signer accepts it. After a refusal those renders read as
published, so the builder does not rebuild them until their render changes again. With the
timer stopped, remove the record:

```bash
sudo rm -rf /var/lib/homelab-builder/published
```

Then drop `last_built` with the command in the `ancestry` section, so the next runs rebuild
every package, the shared ones and daniel-server's first. A package whose render did not change
is published with the same content at the new version, which costs each host one install.

### `reason="no-green"` that persists: master CI has had no green commit

The `sha` label names the oldest commit the builder has not built. It is not the last green commit, and not
always the commit that broke CI.

The first cause is that master CI has had no green commit since that `sha`: its runs failed,
were cancelled or have not finished. To read master CI, run:

```bash
uv run python scripts/diagnostics/probe.py landing
```

Get master green with a pull request, or re-run a cancelled run. The next builder run then
builds the newest green commit, with no edit to the builder's state.

The second cause is a renamed CI job: GitHub shows master green while the reason stays
`no-green`. The builder grades each commit over `CI_CONTEXTS`, which the host package renders from
`ci_required_contexts`. No commit carries the old context, so no commit is ever green. Change
`ci_required_contexts` in `estate/vars.yml` to the new name, spelled exactly as `ci.yml`'s
`name:`, and merge that. The installed builder still grades with the old name, so it cannot build
that commit. Build one package by hand, as
[When the builder's own package is broken](#when-the-builders-own-package-is-broken) says.

### `reason="keyring"`

The keyring in `homelab-updater`'s render is absent, or its fingerprint differs from
`/etc/homelab-builder/archive-key.fpr`. The builder stages nothing, so no wrong keyring reaches
a host. Compare the fingerprint of the committed keyring with the file on daniel-box:

```bash
gpg --show-keys --with-colons hosts/keys/homelab-archive-keyring.gpg | grep '^fpr' | head -1
cat /etc/homelab-builder/archive-key.fpr
```

Restore a reverted keyring on master. Finish a key rotated on one side only with the rotation
procedure above. The first builder run after the fix builds.

### `reason="ci"`

The builder refuses to grade anything, because `CI_CONTEXTS` is empty or
`CI_ANCESTOR_WALK_MAX` is not a positive integer. Restore `ci_required_contexts` or
`ci_ancestor_walk_max` in `estate/vars.yml` and merge it.

### `reason="token"` and `reason="build"`

`token` means the settings carry no `GITHUB_TOKEN`, or the check-runs API refused the token with
401 or 403. Store a replacement with `secret.py set homelab_builder_github_token`
(**operator-only**). `build` is a render or an `nfpm` run that failed at the chosen commit. Its journal line
names the package, and the fix lands on master.

### `reason="tools"`: a `homelab-tools` pin did not verify

The builder could not fetch a binary that `hosts/packages/homelab-tools/package.yml` pins, or the
download's sha256 differs from the pin. It builds and stages nothing at that commit, and the
journal line names the URL and both digests. Read the line, then check the pin against the
release's checksum file:

```bash
journalctl -u homelab-builder -n 20 --no-pager | grep 'tools:'
```

A digest that differs from a freshly published release means the pin is wrong or the upstream
asset changed. Fix the pin on master: Renovate's manager moves a version and its digest together,
so a hand edit that moved only one is the usual cause. A fetch error alone (a 404 or a timeout)
clears on the next run once the URL answers. The builder keeps a verified download under
`/var/lib/homelab-builder/tools-cache/<sha256>` and checks it again on every use, so deleting
that directory only costs a download.

## The restart contract

`homelab-reconcile` is the only process that starts or restarts a unit outside the boot path,
unless the manifest marks the unit `windowed`. The docstring of `hosts/lib/homelab-reconcile` has
the steps, the restart set, and the rules for a socket and for a unit that a package drops. To
run one reconcile now, run `sudo systemctl start homelab-reconcile`.

- **`windowed` units** are `k3s.service` and `k3s-agent.service`. SUC's upgrade container restarts
  one after it replaces the binary, behind the Plan's `prepare` gates. A changed setting goes live
  at the unit's next start, which the Sunday reboot brings at the latest. To apply one sooner, see
  [Apply a k3s setting before Sunday](../recovery/upgrades/k3s-upgrade.md#apply-a-k3s-setting-before-sunday).
- **A unit that cannot start yet** joins `pending.json`. The run exits 1, so the host holds, and
  the next run tries the unit again.
- **A file a package leaves behind.** `dpkg` removes the files a package shipped. A file that a
  unit or script wrote stays, so the package that drops the unit lists it under `legacy:`. Every
  run removes each listed path that exists (`hosts/lib/homelab-reconcile:remove_leftovers`), and a
  directory only when it is empty, so list a directory after its files. A path that cannot be
  removed is a warning in the journal, never a failed run.
- **What `legacy:` cannot name.** The render refuses a path the package itself installs, because
  every run would delete it, and any path under `/etc/systemd/system`, because reconcile runs no
  `daemon-reload` for it. Remove such a unit file or drop-in by hand, then run
  `systemctl daemon-reload`. A release upgrade can also leave a config file that no package owns
  any more; remove that by hand too.

## Activation, pending state and drift

`dpkg` installs a packaged file and applies nothing. A file entry in a `component.yml` therefore
carries `activate:`, and reconcile runs that action when the installed file's hash changes. It also
runs the action once when a package drops the file, so a reverted sshd drop-in stops applying at
once. A dropped `sysctl` or `modules-load` file waits for the next boot, because loading the files
again does not undo a value. The grammar and the validations are the docstring of `hosts/lib/reconcile_lib/activate.py`.

- **A validation failure holds the host.** The running service stays as it was, and reconcile
  writes `/run/homelab/validate-failed`. `homelab-reboot.timer` refuses to reboot while that
  flag exists.
- **A change that needs a reboot or a hand restart** shows as
  `homelab_host_reboot_pending{host}` or `homelab_host_activation_pending{host,unit}`.
- **Drift is not a failure.** `homelab_host_reconcile_drift{host,arm}` counts the items an arm
  left alone on purpose, and no alert fires on it. To retry them before the host's next package
  version, run `sudo systemctl start homelab-reconcile.service` on the host (**operator-only**).

## The UFW arm

A host package declares firewall rules in a `ufw:` key, and reconcile keeps them
(`hosts/lib/reconcile_lib/ufw.py`). The arm labels every rule it writes `homelab:<id>`, or
`homelab:keep:<id>` for the SSH and join rules that it never deletes. Its docstring records how
`ufw` treats a rule that already exists under another comment.

- **To change a rule, edit its `spec` and keep its `id`.** Never change a `keep` rule in place:
  the arm adds the new rule beside the old one and counts the old one as drift. Delete the old
  one at the host's console with `sudo ufw delete <spec>` (**operator-only**).
- **Reconcile enables UFW** only when `ufw status` reads `Status: inactive`, and only once the
  `ssh-limit` and `lan-ssh` keep rules are present.
- **The arm sets a default policy only when it differs.** On 2026-10-25 two `ufw default` calls
  on an active firewall raced kube-router's sync and dropped loopback traffic on daniel-box,
  which took host DNS and k3s down. A run that finds the loopback rule missing fails, and the
  repair is `sudo ufw reload`.

## The users, libvirt and line arms

Three more arms keep state that `dpkg` does not hold. A manifest that declares nothing for an
arm, and never has, makes the arm run no command. `scripts/renderer/renderer_lib/host_arms.py`
has the keys a component writes, and each module in `hosts/lib/reconcile_lib/` has its own rules.

| Arm | A component declares | A fault holds the host | Drift never holds it |
|---|---|---|---|
| `users` | `users:` with a fixed uid per user | a declared uid that differs from the live uid, a user still missing after `systemd-sysusers` | a user the floor kept |
| `libvirt` | `libvirt:` networks and network filters | a failed define | a removal that libvirt refuses |
| `lines` | `lines:` line or block edits | an edit of an owned file that is not a conffile | none |

- **To change a file another package owns, use the first of these that fits:** a drop-in
  directory the program reads; the line arm, for a conffile or a file no package owns; a homelab
  copy that a unit drop-in names. Never ship the owned path, because `dpkg` then refuses the
  unpack and every later update stops. Never divert it
  ([Each Host Has Its Own Package](../adr/0029-each-host-is-configured-by-its-own-package-not-ansible.md)).
- **The arms delete nothing they did not record.** Removing a user's home, or a line, is an
  operator step. A version that declares nothing expires and removes nothing.
- **A fault in an arm holds the host** like any failed reconcile. *Clearing a host's hold* has
  the commands.
