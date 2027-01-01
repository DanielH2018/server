# Running Without daniel-box

daniel-box has failed for good and no replacement machine is at hand. These steps make
daniel-server the cluster's leader, so the home runs on it alone.

**Nobody has run these steps.** [What is tested, and what is not](#what-is-tested-and-what-is-not)
says which parts have evidence.

## Decide first

- **A replacement machine is on its way, and the home can wait for it:** do not use this page. Follow
  [daniel-box is dead](break-glass.md#scenario-daniel-box-is-dead-daniel-server-survives). It brings
  everything back, and it leaves nothing to undo.
- **daniel-box can be repaired with its own disk:** repair it. Its disk holds the cluster, so nothing
  needs a restore.
- **Neither holds:** go on. You need a shell on daniel-server as your own user, and a machine that is
  signed in to GitHub.

What you get:

- **These come back:** the web entry point, sign-in, DNS, WireGuard, Home Assistant, Zigbee, alerts and
  the apps that daniel-server has room for.
- **These stay off:** Jellyfin and every app that mounts the media library, because the library is on
  daniel-box's disk alone. So do the docs site, the artifact pages, the deploy page and the host
  package repository, which serve daniel-box's own files. The hosts then get no package updates from
  this repo. Ubuntu's own security updates go on.
- **You lose up to 12 hours of changes to the cluster's objects**, back to the newest off-box snapshot.
  The apps' data is not rolled back, because it comes from the copies on daniel-server's disk.
- **Each volume has one copy** until a second server is back.

daniel-server keeps its own name and takes daniel-box's LAN address as a second address. The name
matters because Longhorn's records tie the copies on that disk to it. The address matters because the
agents, the firewalls and the router's port forwards all name it.

## Part 1: start the cluster on daniel-server

Every step is **operator-only**. Run them in one shell on daniel-server.

1. Switch daniel-box off and pull its network cable. **It must never start on this network again with
   its old disk.** It would come up as a second leader with the same address, and daniel-pi0 can wake
   it. Hold that waking too:

    ```bash
    ssh daniel-pi0 /usr/lib/homelab/pi-power-wake hold
    ```

1. Hold deploys, and protect the copies on this disk, by steps 1 and 2 of
   [daniel-box is dead](break-glass.md#scenario-daniel-box-is-dead-daniel-server-survives).
1. Render daniel-box's k3s settings from this repo. Do it before the pull request of part 2, which
   changes the addresses these commands read:

    ```bash
    cd ~/server
    BOX=$(sed -n 's/^server_ip: //p' hosts/daniel-box/vars.yml)
    LINK=$(sed -n 's/^k3s_node_static_link: //p' hosts/daniel-server/vars.yml)
    PI5=$(sed -n 's/^server_ip: //p' hosts/daniel-pi5/vars.yml)
    uv run python scripts/renderer/homelab_render.py host --host daniel-box --out ~/take-over
    R=~/take-over/hosts/daniel-box/root
    grep -H node-ip $R/etc/rancher/k3s/config.yaml.d/50-homelab.yaml; echo "$BOX $LINK $PI5"
    ```

    Go on only when `node-ip` is daniel-box's address and the last line shows three values.

1. Stop the agent, and the timer that installs package changes:

    ```bash
    sudo systemctl mask --now homelab-updater.timer
    sudo systemctl disable --now k3s-agent
    ```

1. Give daniel-server daniel-box's address, now and after each boot. The `ping` must get no answer
   before you add the address:

    ```bash
    ping -c 3 "$BOX"
    printf 'network:\n  version: 2\n  ethernets:\n    %s:\n      addresses: ["%s/24"]\n' "$LINK" "$BOX" |
      sudo sh -c 'umask 077; cat > /etc/netplan/95-take-over.yaml'
    sudo netplan get
    sudo ip address add "$BOX/24" dev "$LINK"
    sudo ufw allow from "$PI5" to any port 6443 proto tcp
    ```

    `netplan get` must list both addresses under the port.

1. Put the server's files in place. k3s reads `90-take-over.yaml` after the agent's own file, so its
   values win. The credentials for the off-box snapshots are on daniel-server already, because its
   weekly restore drill reads them:

    ```bash
    sudo install -d -m 0700 /var/lib/rancher/k3s/server /var/lib/rancher/k3s/server/logs
    sudo install -D -m 0644 $R/etc/rancher/k3s/config.yaml.d/50-homelab.yaml \
      /etc/rancher/k3s/config.yaml.d/90-take-over.yaml
    sudo install -m 0600 $R/var/lib/rancher/k3s/server/audit.yaml \
      $R/var/lib/rancher/k3s/server/authentication-config.yaml /var/lib/rancher/k3s/server/
    sudo install -D -m 0600 $R/var/lib/rancher/k3s/server/manifests/coredns.yaml.skip \
      /var/lib/rancher/k3s/server/manifests/coredns.yaml.skip
    sudo install -D -m 0644 $R/usr/lib/systemd/system/k3s.service.d/50-homelab.conf \
      /etc/systemd/system/k3s.service.d/50-homelab.conf
    sudo ln -s /etc/homelab/etcd-drill-s3.env /etc/rancher/k3s/etcd-s3.env
    sudo test -s /etc/rancher/k3s/etcd-s3.env && echo credentials ready
    ```

1. Copy the cluster token from the agent's settings. The last command must print `1`. If it does not,
   use the copy in [the recovery kit](break-glass.md#the-recovery-kit-everything-needed-from-outside-the-cluster),
   item 2:

    ```bash
    sudo sh -c 'umask 077; . /etc/systemd/system/k3s-agent.service.env
      printf "%s\n" "$K3S_TOKEN" > /var/lib/rancher/k3s/server/token'
    sudo grep -c '^K10.*::server:' /var/lib/rancher/k3s/server/token
    ```

1. Install the server's systemd unit. The k3s program is there already. Run the last command only when
   the two checksums are equal:

    ```bash
    V=$(k3s --version | awk 'NR==1 {print $3}')
    curl -fsSLo ~/take-over/install.sh "https://raw.githubusercontent.com/k3s-io/k3s/$V/install.sh"
    sha256sum ~/take-over/install.sh; grep '^K3S_INSTALL_SHA256=' hosts/bootstrap-host.sh
    ```

    ```bash
    sudo env INSTALL_K3S_EXEC=server INSTALL_K3S_SKIP_DOWNLOAD=true INSTALL_K3S_SKIP_ENABLE=true \
      INSTALL_K3S_SKIP_START=true sh ~/take-over/install.sh
    ```

1. Find the newest snapshot by
   [Listing while k3s is stopped](k3s-etcd-restore.md#listing-while-k3s-is-stopped). Then run the S3
   form of the restore command in [Restoring](k3s-etcd-restore.md#restoring), from `sudo -i` to the
   end of the `k3s server` command. Both read the files you put in place, so they work here unchanged.
   Leave the root shell afterwards with `exit`.
1. Start k3s as the leader:

    ```bash
    sudo sh -c 'rm -f /var/lib/rancher/k3s/agent/client-*.crt /var/lib/rancher/k3s/agent/client-*.key'
    sudo systemctl daemon-reload
    sudo systemctl enable --now k3s
    sudo k3s kubectl wait --for=condition=Ready node/daniel-server --timeout=300s
    ```

    If it does not start, read `/var/log/k3s.log`.

1. Remove the dead server from the cluster. Kubernetes then deletes its stuck pods, and their volumes
   can attach on daniel-server. **The name in this command is `daniel-box`. Never delete
   daniel-server's entry**, which holds the only copies:

    ```bash
    sudo k3s kubectl delete node daniel-box
    ```

1. Rejoin daniel-pi5 with the three agent commands in [Restoring](k3s-etcd-restore.md#restoring). The
   home does not wait for it.
1. Check the volumes, by steps 5 and 6 of
   [daniel-box is dead](break-glass.md#scenario-daniel-box-is-dead-daniel-server-survives). Expect
   `degraded`, which means one copy.

The apps that are tied to daniel-box stay `Pending` until part 2. Those are the web entry point,
sign-in, DNS and Home Assistant among others.

## Part 2: move the apps that are tied to daniel-box

An agent can write this pull request. These lines move the services:

| File | Change |
|---|---|
| `k8s/vars.yml` | `k8s_primary_node: daniel-server`, and `k8s_node_client_ip` reads `hosts[k8s_primary_node].server_ip` |
| `k8s/roles/metallb/files/patches/speaker.yaml` | the node name in `nodeSelector` |
| `hosts/daniel-server/vars.yml` | `server_ip` becomes daniel-box's address. Add `claude_code_triage_enabled: false` and `render_gid`, the number `getent group render` prints there |
| `hosts/daniel-box/vars.yml` | `server_ip` becomes daniel-server's old address, so that no two hosts share one |
| `scripts/lib/inventory_lists.py` | `K8S_HOST = "daniel-server"` |
| `estate/vars.yml`, `k8s/roles/docs/defaults/main.yml` | `artifacts_k8s_node` and `docs_k8s_node` become `daniel-box`, so those two stay off |
| `k8s/roles/pihole/defaults/main.yml` | `pihole_k8s_sibling_guard: false`. The guard lets the first Pi-hole change only while the second one answers, and here neither runs |
| `defaults/main.yml` of `artifacts`, `jellyfin` and `media-volume` | `flux_suspend: true`, so that no deploy waits for an app that cannot start |

Some tests state daniel-box's place or address as a literal, and CI names each one. Change the literal
in the same pull request.

1. Merge the pull request on GitHub once its checks are green. `land.sh` refuses it while the hold is
   set.
1. Clear the hold by
   [Before you clear `DEPLOY_HOLD`](break-glass.md#before-you-clear-deploy_hold-or-resume-a-suspended-tag),
   then start the deploy:

    ```bash
    gh workflow run promote.yml -R DanielH2018/server --ref master \
      -f sha=$(gh api repos/DanielH2018/server/commits/master --jq .sha)
    ```

1. Watch the deploy with `probe.py landing`. A deploy that fails its check puts the old version back, and
   the apps are then tied to daniel-box again. The hold names what failed. Fix that and deploy again, by
   [A held or failed deploy](../deploy/flux-deploy-plane.md#a-held-or-failed-deploy).
1. Check the apps with `probe.py targets` and `probe.py health <svc>`. Then open one app from the LAN
   and one from a phone that is off Wi-Fi.

If the phone gets no answer, the router still ties its port forwards to daniel-box itself and not to
the address. The LAN works, and daniel-pi0's own WireGuard is the way in from outside. Opening the
public names again then needs a change on the router.

Alerts that read daniel-box's own checks fire for as long as it is gone. Once both Pi-holes answer, set
the guard back to `true` in a second pull request. Merge no k3s upgrade meanwhile, because its rollout
includes daniel-box.

## Going back to two servers

The rebuilt machine becomes the leader again, and daniel-server becomes its agent. Plan for the home to
be down meanwhile.

1. Set `DEPLOY_HOLD` as in part 1, and open a revert of part 2's pull request.
1. Take a last snapshot on daniel-server with
   `sudo k3s etcd-snapshot save --name offbox`, and check that it is in the bucket by
   [Listing while k3s is running](k3s-etcd-restore.md#listing-while-k3s-is-running).
1. Stop the leader on daniel-server and take its additions out. `<address>` is daniel-box's, and `<port>`
   is daniel-server's wired port:

    ```bash
    sudo systemctl disable --now k3s
    sudo rm /etc/rancher/k3s/config.yaml.d/90-take-over.yaml /etc/rancher/k3s/etcd-s3.env \
      /etc/netplan/95-take-over.yaml /etc/systemd/system/k3s.service
    sudo rm -r /etc/systemd/system/k3s.service.d
    sudo mv /var/lib/rancher/k3s/server /root/k3s-server-take-over
    sudo systemctl daemon-reload
    sudo ip address del <address>/24 dev <port>
    ```

1. Merge the revert, then follow
   [daniel-box is dead](break-glass.md#scenario-daniel-box-is-dead-daniel-server-survives) from step 3
   with the snapshot you took. Its step 4 starts the agent here, so first run
   `sudo systemctl enable k3s-agent`.
1. Put the rest back:

    ```bash
    ssh daniel-pi0 /usr/lib/homelab/pi-power-wake release
    sudo systemctl unmask homelab-updater.timer
    sudo systemctl start homelab-updater.timer
    ```

## What is tested, and what is not

Checked on 2027-01-01:

- **The pull request of part 2 renders**, in a throwaway copy of the repo. It made 20 of about 16,000
  tests fail. Those that were read state daniel-box's place, address or device number as a literal. The
  copy lacked the Pi-hole line, which that role's own tests render.
- **The commands of part 1 that write files**, in bash and zsh, against a scratch folder.
- **The rendered k3s settings** carry daniel-box's address, and netplan merges the second address with
  the first.
- **daniel-server has room on paper.** All apps together reserve about 22.4 GiB of memory, Jellyfin
  included, and daniel-server can give about 24 GiB with the leader's settings. When it runs short, the
  least important apps wait.
- **The snapshot restore** runs every week in a guest on daniel-server
  ([the drill](k3s-etcd-restore.md#the-full-drill-runs-weekly-in-a-throwaway-guest)).

Not tested:

- A restore on a server whose agent ran there before, and the same server under a new address.
- Longhorn finding its copies again, and the removal of daniel-box's entry after a restore.
- The router's port forwards following the address to another machine.
- daniel-server sends from its own address, and the Pis' firewalls admit daniel-box's. Some readings from
  the Pis can be missing.
- The way back.
