# `hosts/components/tft-dev` — the host half of tft-dev.local (daniel-box)

`homelab-tft-dev.service` runs `tft dev` from the operator's checkout of `DanielH2018/tft-assistant`
(`hosts/components/tft-dev/defaults/main.yml:tft_dev_checkout`). It serves the page files that
checkout holds, around the snapshots of the live tft-assistant pod. The page reloads itself
within a second of a change to those files. `k8s/roles/tft-dev/` routes `tft-dev.local.<domain>`
to it, LAN-only.

## Trust

`tft dev` does no authentication. Two gates stand in front of it:

- ufw admits `tft_dev_port` from the pod CIDR and both node IPs only, because flannel
  masquerades pod-to-LAN traffic to the sending node. The `ufw:` rules in `component.yml`
  declare them.
- Authelia `one_factor` gates `tft-dev.local`, and `public_route: false` on the `tft-dev`
  entry in `k8s/services.yml` renders no public name.

The notes the dev page writes go to a scratch store, which is gone at each restart, so a
write that gets past both gates reaches nothing kept. The unit reads no credential and no
Riot key.

The unit sees three paths of the operator's home directory, all read-only: the checkout, uv's
Pythons and the read-only kubeconfig
(`hosts/lib/tests/host_baselines/test_tft_dev_component.py::test_the_page_sees_three_read_only_paths_of_the_home_directory`).
Its virtualenv and uv cache sit in `/var/cache/tft-dev`.

## Notable

- **The unit reads the Service's ClusterIP once, at start.** The host resolves no cluster
  name, so `ExecStart` asks the read-only `kubectl` for it. A failed lookup fails the start,
  and systemd retries it, so after a boot the page comes up once the API server answers. A
  recreated Service gets a new address; restart the unit after one.
- **No checkout, no unit.** `ConditionPathExists` skips the unit when the checkout is absent,
  so a rebuilt host starts it once the operator clones the repository.
- **The page shows the checkout's working tree.** A branch checked out there is what the page
  shows; a session working in a worktree of the app repository needs its own `tft dev`.
- **The unit picks up a change to the app's Python only at its restart.** A change under
  `web/` needs none.
- **The start takes `uv.lock` as it is.** `--frozen` stops uv from writing the lock file, which
  the unit cannot. A Python version the checkout pins and uv has not installed fails the start:
  run `uv sync` in the checkout once, which installs it.
- **A checkout that is deleted and cloned again needs a restart of the unit**, because the bind
  still holds the deleted directory.

## Deploy

`homelab-daniel-box` ships it. To restart it after a Service recreation or a Python change,
run `systemctl restart homelab-tft-dev.service` on daniel-box as the deploy user. A polkit rule
admits that one verb on that one unit
(`hosts/lib/tests/host_baselines/test_tft_dev_component.py::test_the_deploy_user_may_restart_the_page_and_nothing_else`).
