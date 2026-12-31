# Upgrading Ubuntu

No package depends on one Ubuntu release, and the `host_packages` container suite runs on every
release the fleet runs or is moving to. One host moves at a time: daniel-server, then daniel-box.
daniel-pi0 moves on its own, at any time after daniel-server, and neither other host waits for it:
the Pi gets no work daniel-box or daniel-server could do (operator ruling, 2026-11-12), and its
arm64 Raspberry Pi image proves little about daniel-box. Each step is **operator-only**, apart from the
matrix PR.

daniel-pi5 moves on its own, after daniel-server. It takes the cluster node steps, run from
daniel-box where the step says so. Of the boot partition check at the end, it takes only the
`ls /boot/firmware/current` command. It has no log2ram. Nobody has tried this on daniel-pi5.

The commands run in one of two shells. A command written with `sudo` runs from the operator's
`ubuntu` shell. A command written without `sudo` between *Open a root shell* and the reboot runs
in that held root shell. `kubectl` in the `ubuntu` shell uses the read-only kubeconfig at
`~/.kube/config`, which reads nodes, Longhorn nodes and snapshot records and changes nothing.
Every `k3s` subcommand needs root.

**Do not start an upgrade that can run into Sunday between 02:00 and 10:00 UTC.** The weekly clean-up,
firmware, kernel and reboot timers run then, and the reboot does not check for a running upgrade.

1. To make the host's package one the suite has tested on the target, merge a PR that adds the
   release to the `host_packages` matrix in `.github/workflows/ci.yml`, with the suite green. The
   PR makes the same edit to `.github/workflows/host-test-image.yml`. No test compares that
   file with `ci.yml`. Until that workflow has published the new release's image, the new leg
   builds from the Dockerfile. Skip this step when the matrix already lists the release.
1. Stop updates on the host, as
   [Stopping updates on one host](../../deploy/host-packages.md#stopping-updates-on-one-host)
   describes, so no package installs during the upgrade. `HostUpdateStale` can fire while the
   timer stays masked, which is expected.
1. On the host, mask every other timer that runs apt or restarts the host, from the `ubuntu`
   shell. On daniel-pi0, leave `watchdog.service` running: it runs no load test, so a busy upgrade does
   not trip it. The *Verify* steps unmask the timers.

    ```bash
    sudo systemctl mask --now homelab-apt-autoremove.timer \
      homelab-dpkg-purge.timer apt-daily.timer apt-daily-upgrade.timer homelab-reboot.timer
    ```

    - On daniel-pi0, also run `sudo systemctl mask --now homelab-kernel-upgrade.timer`.
    - On daniel-box, also run `sudo systemctl mask --now homelab-firmware-update.timer`.

1. Install the updates the current release has pending, from the `ubuntu` shell.
   `do-release-upgrade` refuses to start while any are pending, with `Please install all
   available updates for your release before upgrading.` It also refuses while the host awaits
   a restart, with `You have not rebooted after updating a package which requires a reboot`.

    ```bash
    sudo apt update
    apt list --upgradable
    ls /var/run/reboot-required
    ```

    - When the list holds only Ubuntu packages, run `sudo apt full-upgrade`.
    - When it holds a `homelab-*` package, master published one while updates were stopped.
      Install it through the updater, never with apt, because only the updater runs
      reconcile: run `sudo systemctl start homelab-updater.service`, then list again.
    - When `ls` prints `/var/run/reboot-required`, run `sudo reboot`, then list again from a new
      `ubuntu` shell. daniel-box needed this on 2026-11-21 after a kernel update.

1. On a cluster node, pause system-upgrade-controller and check the cluster, both from daniel-box.
   The label stops a promoted k3s bump from starting a Job on the node. Go on only when the gate
   exits 0. daniel-box's restart runs at `k3s_restart_window` in
   `hosts/daniel-box/vars.yml`, so pick a quiet slot outside that window.

    ```bash
    sudo k3s kubectl label node <node> homelab/k3s-upgrade-paused=true
    sudo python3 /usr/lib/homelab/k3s_gates.py host --server https://127.0.0.1:6443 \
      --token-file /run/credstore/k3s_readonly_token \
      --ca-file /var/lib/rancher/k3s/agent/server-ca.crt
    ```

1. On daniel-box, take an etcd snapshot from the `ubuntu` shell, before the root shell opens.
   daniel-box is the only control-plane and etcd node, and the scheduled snapshots can be 12 hours
   old. `k3s etcd-snapshot` reads the server token under `/var/lib/rancher/k3s/server/`, so it
   needs root. Without `sudo` it looks under `~/.rancher/k3s/` and fails with
   `open /home/ubuntu/.rancher/k3s/server/token: no such file or directory`. The k3s binary lives
   at `/usr/local/bin/k3s`, which no apt package owns, so the release upgrade leaves k3s at the
   version that wrote the snapshot.

    ```bash
    sudo k3s etcd-snapshot save
    ```

    The save prints one `Unknown flag ... found in config.yaml, skipping` warning for each drop-in
    key that `etcd-snapshot` has no flag for, such as `disable` and `kubelet-arg`. Those warnings
    are expected.

    The save inherits the drop-in's `etcd-s3`, `etcd-s3-config-secret` and
    `etcd-snapshot-compress` keys, so k3s writes a compressed local copy and uploads a second
    copy to R2. The drop-in's `etcd-snapshot-name: offbox` names scheduled snapshots only. An
    on-demand save is named `on-demand-daniel-box-<unix-timestamp>.zip`. Record that name in the
    issue that tracks the upgrade: a restore takes it, and the runbook's *Listing while k3s is
    stopped* filters on the `offbox-` prefix, so that listing omits it.

    Confirm that both copies exist. The newest snapshot shows two rows with that name, one
    `file://` and one `s3://`, and each reads `true`. The read-only kubeconfig reads these records,
    so this command needs no `sudo`:

    ```bash
    kubectl get etcdsnapshotfiles.k3s.cattle.io --sort-by=.status.creationTime \
      -o custom-columns=NAME:.spec.snapshotName,LOCATION:.spec.location,READY:.status.readyToUse \
      | tail -2
    ```

    Then, from `~/server`, run the restore runbook's gates against the name. They check that the
    weekly listing drill passed and that the cluster token has an off-box baseline. Without that
    token no snapshot decrypts. The script exits 0 when all three gates pass. It runs as `ubuntu`
    without `sudo`: run as root, `uv run` writes root-owned files into the checkout.

    ```bash
    uv run python scripts/deploy_tools/runbook_gates.py etcd-restore <snapshot-name>
    ```

    Go on only when both `s3://` and `file://` rows read `true` and the gates exit 0. A restore
    follows *Restoring* in [`docs/recovery/k3s-etcd-restore.md`](../k3s-etcd-restore.md): the S3 form passes
    the bare name, and the local form passes the file's full path.

1. Open a root shell with `sudo -i` and keep it open. Every command from here up to the reboot
   runs in it, without `sudo`, unless its step names the `ubuntu` shell. The upgrade replaces
   sudo, so no step after this one depends on `sudo` working until the sudo check passes.
1. Copy aside the apt sources the host's packages own. `do-release-upgrade` writes
   `Enabled: no` into every source whose URI is not an Ubuntu mirror. That covers
   `homelab.sources`, which `homelab-updater` reads as its only source list. It also covers
   `github-cli.sources` on the cluster nodes and `homelab-google-chrome.sources` on daniel-box.
   Unowned files in the
   directory are left out, and `do-release-upgrade` disables those for good.

    ```bash
    install -d -m 0700 /root/pre-release-upgrade
    dpkg -S '/etc/apt/sources.list.d/*' | awk '{print $NF}' \
      | xargs cp -a -t /root/pre-release-upgrade/
    ls -l /root/pre-release-upgrade
    ```

    The listing holds only the files a package owns, so a source file that no package owns is
    missing from it by design.

1. On daniel-pi0, lift the `log2ram` hold for the run, in the root shell. A held package stays
   on the old release's version. Stop the timer that re-applies the hold daily, because the
   upgrade can run past its 05:05 UTC slot. The release upgrade ends in a reboot, which is the
   planned window the hold waits for: the boot remounts `/var/log` as a tmpfs, starts the
   timer, and `homelab-log2ram-hold.service` holds the package again.

    ```bash
    systemctl stop homelab-log2ram-hold.timer
    apt-mark unhold log2ram
    ```

1. Stop `do-release-upgrade` from removing the homelab packages. Once their source is
   disabled, it counts every `homelab-*` package as obsolete. It reads `/etc/update-manager/release-upgrades.d/*.cfg` over its own
   config, so this drop-in skips the removal:

    ```bash
    printf '[Distro]\nRemoveObsoletes=False\n' \
      > /etc/update-manager/release-upgrades.d/90-homelab.cfg
    ```

1. Upgrade the host. Do not reboot yet. `do-release-upgrade` runs inside a GNU screen window,
   so a dropped SSH session reattaches with `screen -r`. Keep a console on standby anyway. If it
   shows *Foreign Packages Installed*, answer `y`, because its default aborts the upgrade. At
   its closing `Restart required` prompt, answer `N`: the next two steps run before the reboot.

    ```bash
    do-release-upgrade
    ```

    On daniel-pi0 the upgrade takes about four hours (20:34 to 00:30 UTC on 2026-11-21 to
    2026-11-22), and the `ubuntu` SSH session can drop or stall under load. From a new session,
    `sudo screen -d -r` takes the window back. The `console-setup` character-set dialog
    appears there: Enter keeps the installed setting.

1. Put the sources back and remove the drop-in. Until this step runs, `homelab.sources` reads
   `Enabled: no`, so the updater sees no repository and the verify step's `dpkg --verify`
   fails. The copy gives `/etc/apt/sources.list.d` the staging directory's mode 0700, so the
   `chmod` restores 755, without which apt reports `Permission denied` for non-root reads.

    ```bash
    cp -a /root/pre-release-upgrade/. /etc/apt/sources.list.d/
    chmod 755 /etc/apt/sources.list.d
    rm /etc/update-manager/release-upgrades.d/90-homelab.cfg
    ```

1. Check that the upgraded sudo still reads the host-hardening drop-in, from the held root shell.
   From 26.04 on, `/usr/bin/sudo` is an alternative. `ubuntu-minimal` and
   `ubuntu-server-minimal` depend on `sudo-rs`, which registers at priority 50 against classic
   sudo's `/usr/bin/sudo.ws` at 40, so the upgrade selects sudo-rs. The host stays on sudo-rs.
   `/etc/sudoers.d/10-timestamp` sets only `timestamp_timeout=60`, which both implementations
   parse, so `visudo -c` passes and prints no `unknown setting` line. sudo-rs keeps one
   credential record per terminal.

    ```bash
    update-alternatives --query sudo
    visudo -c
    ```

    Then, from a second SSH session as the operator, run `sudo -k && sudo true`. It asks for
    the password once and prints no warning. If `visudo -c` fails or the second session's sudo
    refuses, select classic sudo from the held root shell and check again, then record the
    failure in the PR or issue that tracks the upgrade:

    ```bash
    update-alternatives --set sudo /usr/bin/sudo.ws
    visudo -c
    ```

    Do not edit `/etc/sudoers.d/10-timestamp` on the host. The `host-hardening` package owns
    it, so the verify step's `dpkg --verify` reports the edit and the next update restores the
    file. A setting either implementation's `visudo` refuses fails
    `hosts/lib/tests/host_baselines/test_pi_host_hardening.py::test_visudo_accepts_the_sudoers_file_and_rejects_a_broken_copy`.
    Reboot only once the second session's sudo works and the step that puts the sources back
    has run:

    ```bash
    reboot
    ```

    A host that rebooted before the sources went back takes that step from the `ubuntu` shell,
    before the verify step:

    ```bash
    sudo cp -a /root/pre-release-upgrade/. /etc/apt/sources.list.d/
    sudo chmod 755 /etc/apt/sources.list.d
    sudo rm /etc/update-manager/release-upgrades.d/90-homelab.cfg
    ```

1. Verify the host against the release, from a new `ubuntu` shell. The reboot ended the root
   shell, and the sudo check above proved `sudo` works. `lsb_release -rs` prints the target
   release, `dpkg --verify` prints nothing, and the reconcile start exits 0. `dpkg --verify` needs
   `sudo`: as `ubuntu` it reports every root-only file it cannot read as `missing`.

    ```bash
    lsb_release -rs
    sudo dpkg --verify homelab-tools homelab-updater homelab-<host>
    sudo systemctl start homelab-reconcile.service
    ```

1. On a cluster node, check that AppArmor labels the containers as it did before the upgrade.
   [AppArmor on a k3s node](../../deploy/host-packages.md#apparmor-on-a-k3s-node) explains each line. The first command prints the profile's opening
   line with `var/lib/rancher/k3s/data` in its attachment. The second prints nothing: a line it
   prints is a container with a stacked label. The third prints nothing either: a line it
   prints is a signal from runc that a container refused, and that container cannot be
   stopped. The fourth counts the denials since the boot. Read any it counts with the same
   `grep` without `-c`.

    ```bash
    grep '^profile runc ' /etc/apparmor.d/runc
    ps -eo label=,pid=,comm= | grep '//&'
    sudo grep 'apparmor="DENIED" operation="signal"' /var/log/audit/audit.log | grep 'comm="runc"'
    sudo grep -c 'apparmor="DENIED"' /var/log/audit/audit.log
    ```

    Also check that no pod is stuck in `Init`, from daniel-box. The stacked label held Traefik
    and Authelia there for 12 minutes on 2026-11-21 (issue 9833). The kernel log shows no
    denial, because auditd takes them, so read `/var/log/audit/audit.log` as above and never
    `journalctl -k`.

    ```bash
    kubectl get pods -A | grep Init
    ```

1. Resume updates as
   [Stopping updates on one host](../../deploy/host-packages.md#stopping-updates-on-one-host)
   describes, then run the updater once. Only the updater writes the two metrics the next step
   reads, so until this run they hold their pre-upgrade values. The run also installs whatever
   master published meanwhile.

    ```bash
    sudo systemctl start homelab-updater.service
    dpkg-query -W homelab-<host>
    ```

    When reconcile fails in this run, the updater writes `/var/lib/homelab-updater/hold`. A
    held host installs only a newer host package, and every other updater run exits 0 with `held
    since a failed reconcile` in its journal, so `dpkg-query` keeps printing the same version. A failed
    reconcile in the verify step writes no hold, because only the updater writes it, but the
    same failure here does. Read the cause in `journalctl -u homelab-reconcile`. When the fix is
    a newer host package, the host installs it once the builder has published it. To install it
    at once, clear the hold by hand:

    ```bash
    sudo /usr/lib/homelab/homelab-updater --clear-hold --install-newest
    ```

    When the failure was transient and the installed package is fine, run `sudo
    /usr/lib/homelab/homelab-updater --clear-hold` instead. It reruns reconcile against the
    installed package. [Clearing a host's hold](../../deploy/host-packages.md#clearing-a-hosts-hold) has both levers.

1. Read Prometheus. `homelab_host_reconcile_ok{host="<host>"}` reads 1, and
   `homelab_host_applied_info{host="<host>"}` carries the version `dpkg-query` printed.
1. On the host, unmask the timers that the stop step masked.

    ```bash
    sudo systemctl unmask homelab-apt-autoremove.timer \
      homelab-dpkg-purge.timer apt-daily.timer apt-daily-upgrade.timer homelab-reboot.timer
    sudo systemctl start homelab-apt-autoremove.timer \
      homelab-dpkg-purge.timer apt-daily.timer apt-daily-upgrade.timer homelab-reboot.timer
    ```

    - On daniel-pi0, do the same for `homelab-kernel-upgrade.timer`, then check the watchdog with
      `systemctl is-active watchdog.service`.
    - On daniel-box, do the same for `homelab-firmware-update.timer`.

1. On a cluster node, remove the label from daniel-box. system-upgrade-controller resumes on the
   node.

    ```bash
    sudo k3s kubectl label node <node> homelab/k3s-upgrade-paused-
    ```

    If the k3s pin moved while the node was paused, follow
    [Check a node's binary after a pause](k3s-upgrade.md#check-a-nodes-binary-after-a-pause)
    once the node runs the new version.

1. On daniel-pi0, check the boot partition.
   `piboot-try` replaces `flash-kernel` from 26.04 on. It moves the boot assets into
   `/boot/firmware/current/` and puts `os_prefix` lines at the top of `config.txt`, keeping
   pi-tuning's lines. The first command lists the assets, and the second prints `2`.

    ```bash
    ls /boot/firmware/current
    grep -c -e '^gpu_mem=16' -e '^dtparam=watchdog=on' /boot/firmware/config.txt
    ```

A host that fails the verify step stays stopped, with its updater timer masked. When a package
fixes the failure, merge it and wait until the builder has published it, then take the resume
step: its updater run installs the fix before it reconciles. A host resumed before the fix was
published is already held, and it installs the fix by itself once that is published. Then continue
from the Prometheus read. A
host that fails the Prometheus read holds, so mask its timer again.
Either host keeps its pause label. Its rollback is a
rebuild on the previous release with `bootstrap-host.sh`. A cluster node follows
[Rebuilding a cluster node](../../deploy/host-packages.md#rebuilding-a-cluster-node), and the Pi follows
[Scenario: daniel-pi0 must be rebuilt from a blank SD card](../break-glass.md#scenario-daniel-pi0-must-be-rebuilt-from-a-blank-sd-card).
