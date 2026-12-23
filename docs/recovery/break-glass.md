# Break glass — rebuilding or recovering the lab without the author

This page is the single entry point for two situations: the author is unavailable and
something is red, or daniel-box (or the author's own machine) is gone entirely. It assumes
the reader is either a second person holding a phone and the password manager, or the
author working from a replacement machine after total loss. It links to the runbook that
covers each step in depth rather than repeating their procedures — follow the link, not a
summary of it.

**Read the *documented vs drilled* table below before trusting any step.** Several
procedures here have never been executed end to end. A runbook that has not been drilled
can still be the right thing to run — it is usually still better than improvising — but
know which one you are relying on before you start.

## Reading the runbooks when the docs site is down

Every alert's `runbook_url` points at `docs.daniel-hunter.com`. That site is a pod on
daniel-box, behind Traefik and Authelia, so it is down in most of the outages this page covers.
Two copies of every page do not depend on the cluster:

- **GitHub.** The repository is public, and every page is under
  [`docs/`](https://github.com/DanielH2018/server/tree/master/docs). This page is
  [`docs/recovery/break-glass.md`](https://github.com/DanielH2018/server/blob/master/docs/recovery/break-glass.md).
- **The hosts.** daniel-box and daniel-server each hold a checkout at `~/server`, so the pages
  are under `~/server/docs/`.

A runbook URL maps to a file by its path: drop the host, add `docs/` in front, and replace the
trailing slash with `.md`. `https://docs.daniel-hunter.com/recovery/k3s-etcd-restore/` is
`docs/recovery/k3s-etcd-restore.md`. A URL that names a directory, such as `/adr/`, is that
directory's `index.md`, and the part after `#` is a heading on the page.

The generated pages under `docs/reference/` are committed too. A table that a page pulls in
from a generated fragment shows on GitHub as its include line, such as
`--8<-- "assets/generated/fragments/longhorn-tiers.md"` in
`docs/recovery/longhorn-disaster-recovery.md`. The table is that file under
`docs/assets/generated/fragments/`.

## The recovery kit — everything needed from outside the cluster

Use these in this order. Each lives in the password manager unless the citation says
otherwise; none of the values below are secrets themselves, only names and locations.

**The password manager must not be only the lab's own vault.** Vaultwarden runs in the
cluster (`k8s/roles/vaultwarden/`), and its volume backs up to R2. The R2 credentials are in
`secrets/secrets.yml`, which only the recovery key (item 1) or daniel-box's key decrypts. A kit
whose only copy is in Vaultwarden is locked inside the cluster it recovers. Keep these values
somewhere that does not depend on the lab. A copy inside Vaultwarden is allowed when it is not
the only copy:

- the recovery age key (item 1) and the cluster age key (item 10);
- the k3s cluster token (item 2);
- the host-package archive signing key (item 9);
- the Cloudflare, R2 and B2 console logins and their 2FA recovery codes;
- the router admin login;
- the GitHub login and its recovery codes;
- the Vaultwarden master password and its 2FA recovery code.

This page does not say where that copy is kept, because the repository is public. Ask the
operator. *Scenario: the password vault is unreachable* below covers reading the vault while
the lab is down. *The offline vault export* below is the operator's export routine.

1. **The off-box recovery age key.** A password-manager-held age keypair, added as a SOPS
   recipient on 2026-06-11 so `secrets/secrets.yml` survives losing every host's own key.
   The host recipient of `secrets.yml` and the cluster files is `daniel-box`. `daniel-pi`'s
   key was removed on 2026-10-03, because the Pi is driven over ssh and never decrypts.
   `daniel-server`'s user-home key was retired on 2026-11-09 (#6643), so the recovery key and
   `daniel-box`'s key are the only two that decrypt those files. The recovery key decrypts
   the SOPS-encrypted secrets file; nothing else in this list works without it if
   `daniel-box`'s own key is also gone.
   The password manager holds this key beside the cluster key (item 10), which never
   decrypts `secrets.yml`. To tell the two entries apart before you decrypt, print the public
   half of the key you loaded with `age-keygen -y`. The recovery key's public half is the
   first recipient of the generic rule in `secrets/.sops.yaml`. The cluster key's public half
   is the first recipient of the two cluster rules. The recovery key's entry dates from
   2026-06-11 and the cluster key's from 2026-10-15. The 2026-11-20 drill loaded the cluster
   key first, and `sops` reported that no identity matched any of the recipients.
   The password manager holds the only copy of the recovery key. The operator ruled on
   2026-11-20 against a second offline copy
   ([#8522](https://github.com/DanielH2018/server/issues/8522)), so losing the password
   manager together with daniel-box loses every value in `secrets.yml`. That ruling predates
   the vault's move into the cluster on 2026-11-26. If the password manager is Vaultwarden, the
   key's one copy sits behind the key itself, so the ruling is the operator's to revisit. The
   rule in this section's introduction applies until then.
   Source: `secrets/.sops.yaml` (recipient comments above the `age:` line).

2. **The k3s cluster token.** A copy taken out-of-band on 2026-08-23, matching
   `/var/lib/rancher/k3s/server/token` on daniel-box at the time of copy. The password
   manager holds the copy. Since
   2026-08-20 (`--secrets-encryption` armed), the etcd snapshot cannot decrypt Secrets, CA
   certs, or the service key without this token — restoring onto a *replacement* host is a
   no-op without it. Restoring onto daniel-box's own intact disk does not need it.
   On a daniel-box rebuild the token goes to that path. On a daniel-server rebuild it goes to
   the agent's env file, `/etc/systemd/system/k3s-agent.service.env`, which the installer writes.
   The repo does not record the entry's title, so find the entry by its date and its shape:
    - the entry dates from 2026-08-23, unless a later rotation re-copied it;
    - the value is one line in k3s's full token format, `K10<64 hex digits>::server:<secret>`.
      An age key starts `AGE-SECRET-KEY-`, so the entries of items 1 and 10 cannot pass for it.
   Source: `docs/recovery/k3s-etcd-restore.md` ("Since 2026-08-20…" section) and *Rebuilding a cluster
   node* in `docs/deploy/host-packages.md`.

3. **The etcd snapshot.** Off-box copies land in `s3://<r2_bucket>/etcd-snapshots/`, named
   `offbox-<node>-<unix-timestamp>.zip`. k3s uploads one at 00:00 and 12:00 and keeps 28.
   Local
   copies (daniel-box's own disk, not survivable in a total-loss event) sit at
   `/var/lib/rancher/k3s/server/db/snapshots/`, compressed, named `offbox-*`, taken at 00:00
   and 12:00, 28 retained. Credentials to reach the R2 copy are in
   `/etc/rancher/k3s/etcd-s3.env` on daniel-box — rendered from SOPS, so item 1 or an
   intact host key is the way back to them if that file itself is gone. A restore from a
   local snapshot passes `--etcd-s3=false`, and an S3 restore keeps its explicit
   `--etcd-s3-*` flags, because the server's drop-in enables S3 through a Secret a restore
   cannot use.
   Source: `docs/recovery/k3s-etcd-restore.md`, *Where the snapshots are* and *Restoring*.

4. **Longhorn's B2 and R2 backup targets.** Every PVC's data, split across two targets by
   volume: B2 (`s3://daniel-server-kopia@us-east-005/longhorn`, credential Secret
   `longhorn-b2`, rendered from the `longhorn_b2_*` SOPS keys) holds everything not
   explicitly routed to R2; R2 (credential Secret
   `longhorn-r2`, rendered from the `r2_*` SOPS keys) holds the daily tier. The
   generated tier table in `docs/recovery/longhorn-disaster-recovery.md` lists its
   volumes, which include the password vault, `vaultwarden-data`. Both
   credential sets decrypt from SOPS, so item 1 gates this too.
   Source: `docs/recovery/longhorn-disaster-recovery.md` ("Two targets") and
   `docs/adr/0014-kopia-retired-longhorn-owns-the-b2-credentials.md`.

5. **Console logins for the lab's third-party accounts.** Cloudflare (the domain's
   registrar and DNS host, plus R2 and Workers), Backblaze B2, GitHub, Healthchecks.io,
   Uptime Robot, Discord, the Gmail account Alertmanager sends from, Mullvad, ForwardEmail
   and Bitwarden's push relay. Losing the Cloudflare login loses the domain and its DNS
   together. These are third-party account credentials, not SOPS secrets — they live in the
   password manager only. [External dependencies](../edge/external-dependencies.md#accounts)
   says what each account carries. `docs/reference/secrets.md`'s `external` tier tracks *rotation dates* for the
   tokens SOPS holds (the Cloudflare DNS token, webhook URLs, and similar), not the console
   login itself; the console login is the thing that lets a locked-out operator regenerate
   one of those tokens by hand. The Healthchecks.io check period/grace settings live only
   in that console — nothing in the repo can set them.
   Source: `docs/reference/secrets.md` (`external` section) and
   `docs/monitoring/alerting/healthchecks-io-deadman.md` ("Period and grace").

6. **The router's WireGuard port-forward.** UDP `51820` forwards to daniel-box, where
   wg-easy runs as a k8s workload (`k8s/roles/wg-easy/`). If daniel-box is rebuilt on new
   hardware, the forward's destination IP needs updating to match; the client subnet
   (`10.8.0.0/24`) and admin UI (`wg-easy.daniel-hunter.com`, behind Authelia) do not
   change. The router also forwards `51822/udp` to `daniel-pi`, whose wg-easy is the backup
   way in when the cluster's endpoint is down. The operator confirmed that forward on
   2026-12-16. If the Pi is rebuilt, the forward's destination must match `server_ip` in
   `hosts/daniel-pi/vars.yml`.
   Source: `docs/edge/wireguard-private-homelab-access.md` ("Server-side networking"), and
   [External dependencies](../edge/external-dependencies.md#router) for every forward.

7. **The way in on a host with no age key yet.** The operator runs `age-keygen` by hand, or places the recovery private key (item 1) at
   `~/.config/sops/age/keys.txt` instead. The host package supplies `sops` and `age`. After
   that, the host can decrypt `secrets/secrets.yml`, and *The age keys* below says which
   hosts hold a key.
   Source: *The age keys* below, and *Adding a host* in `docs/deploy/host-packages.md`.

8. **A GitHub-hosted repo bundle, refreshed alongside the age-key backup.** GitHub holds
   the only off-site copy of the encrypted `secrets.yml` and of every role and host package;
   the age key alone cannot reconstruct it. Keep a `git bundle create … --all` snapshot in
   the same off-site place as the recovery age key so a simultaneous loss of both hosts and
   GitHub itself does not strand everything else on this list. To clone from the bundle, run
   `git clone homelab-<date>.bundle server`. The clone's `origin` is the bundle file, so once
   GitHub answers again, point it back with
   `git -C server remote set-url origin https://github.com/DanielH2018/server.git`.
   The bundle carries no issue history,
   so beside it keep the `claude` issue register exported by `findings.py export`: every
   refuted and accepted ruling lives only on GitHub, and without it the next review re-files
   them. Keep Claude's memory notes there too, as `homelab-memory-<date>.tar.gz`, because they
   exist only on the lab's hosts.
   Each refresh ends with `scripts/secrets_mgmt/recovery_kit.py record`. The daily
   secret-rotation audit reads that stamp, and `RecoveryKitStale` fires once the kit is older
   than its limit.
   The bundle is also the render source for break-glass promotion (*Scenario: GitHub, GHCR or
   Sigstore is unreachable*), so a refresh covers that use too. Beside it the kit holds the
   **break-glass private key**, a password-protected cosign key whose public half the flux role
   commits (`flux_break_glass_public_key`). It is a second signing identity: it never enters
   the repo, CI or a host, and its only use is the scenario below. Beside the key it holds
   `cosign-linux-amd64`, the program that signs with it. Download it by hand while GitHub answers,
   at the `COSIGN_VERSION` that `.github/workflows/promote.yml` pins, and check it against that
   file's `COSIGN_SHA256`. The kit also holds image
   archives for a rebuilt cluster that cannot reach GHCR or Docker Hub, refreshed with the
   bundle. It holds the three Flux controller images that
   `k8s/roles/flux/files/gotk-components.yaml` pins at `flux_version`, and zot's two images:
   zot itself (`zot_k8s_image`) and the `zot-htpasswd` init container's
   (`zot_k8s_htpasswd_image`). Each archive is the pinned image's whole index as an
   OCI layout, because the manifests name the index digest. Docker's classic image store saves
   one platform's image under a manifest of its own, so a node that imports that archive holds
   the image under a digest no Deployment names. crane writes the same archive whichever store
   the saving machine runs. `scripts/deploy_tools/fresh_cluster_drill.py build` writes the list to `images.json`, and
   `flux-deletion-drill` writes each archive with two commands:

   ```bash
   crane pull --format=oci "$ref" layout/
   uv run python scripts/deploy_tools/fresh_cluster_drill.py archive --layout layout/ --ref "$ref" --out image.tar
   ```

   The second command checks that the layout holds the pinned digest and names it for
   containerd.
   Source: `docs/recovery/longhorn-disaster-recovery.md` ("The off-site recovery kit").
    - **The offline bootstrap files.** Copy `hosts/bootstrap-host.sh` and
      `hosts/keys/homelab-archive-keyring.gpg` from the clone into one directory first, because
      the script reads the keyring beside itself and finds none inside the clone. From that
      directory, `sudo ./bootstrap-host.sh <host> --offline <kit-dir>`
      reads every fetch from the kit directory and checks each file against the pin the download
      path checks. A file that is missing or differs from its pin stops the script and names
      the file. The kit holds no `age` package, so step 3 installs it from Ubuntu's archive,
      which step 5 also needs for the packages' Depends, `log2ram` on the Pi among them. The
      directory holds, for the node's architecture:
        - `install.sh` at `K3S_VERSION`, whose sha256 is `K3S_INSTALL_SHA256` in the script;
        - the `k3s` binary (`k3s-arm64` on arm64) and the release's `sha256sum-<arch>.txt`;
        - the `nfpm` and `uv` archives that the script's pins name:
          `nfpm_<version>_Linux_x86_64.tar.gz` and `uv-x86_64-unknown-linux-gnu.tar.gz` on
          amd64, or the arm64 files the same pins name;
        - `tools-cache/`, the files that `homelab-tools`' `tools.json` pins, each named by its
          sha256, which the build reads instead of downloading;
        - `uv-cache/` and `uv-python/`, uv's package cache and the interpreter at
          `host_python_version`, which `uv run --offline` reads.
        - `kit-stamp`, one `<key> <value>` line per pin the kit holds a copy of: uv.lock's
          sha256, `host_python_version`, `K3S_VERSION`, the sha256 of the `tools` and
          `tools_on` blocks of `hosts/packages/homelab-tools/package.yml`, and each archive's
          pinned sha256 for both architectures, plus the commit the kit was stocked from.

      `uv run python scripts/validate/bootstrap_kit.py stock <new-kit-dir>` stocks the
      directory for amd64 and arm64 from the checkout it runs in, so run it from a clean
      checkout of master. It refuses a directory that already holds files, so the bundle and
      the keys beside it are never overwritten. It writes `kit-stamp` last.

      Before step 1 the script refuses a kit whose `kit-stamp` is missing, empty or differs
      from the script's pins and, with `--local-build`, from the clone's `uv.lock`, its
      homelab-tools pins and its `host_python_version`. The refusal names each entry that
      moved and the commit the kit was stocked from, so a clone of that commit from the
      bundle still builds. No CI job compares the kit with master: the operator ruled on
      2026-12-18 that the nightly sweep no longer checks it, because Renovate moves these
      pins often. The refusal at use time is the only signal that the kit is stale, so
      restock the kit by hand after a bump you want it to carry. With `--local-build`, the
      script prints that the clone is unchecked, because it makes neither GitHub read.

9. **The host-package archive signing key.** The `homelab_builder` role generated it once on
   daniel-box (H3), and the `builder` component has run the builder since H7.41b. The key sits in
   `homelab-signer`'s GnuPG home `/var/lib/homelab-signer/gnupg/` (mode 0700). Every host's apt
   trusts its public half. Nothing removes that home. The password manager holds the copy,
   which the operator exports once:
   `sudo -u homelab-signer gpg --homedir /var/lib/homelab-signer/gnupg --armor
   --export-secret-keys`. Then stop the agent that the export starts, with
   `sudo -u homelab-signer gpgconf --homedir /var/lib/homelab-signer/gnupg --kill gpg-agent`.
   Left running, it is another uid's process in the operator's login slice. The worktree
   tools cannot read such a process's cwd, so they treat every worktree as in use.
    - **To restore it** onto a rebuilt daniel-box, install `homelab-daniel-box` first (the
      bootstrap does). The package declares the two users and creates the directories. As
      `homelab-signer`, import the copy with
      `gpg --homedir /var/lib/homelab-signer/gnupg --batch --import`. The builder's next run
      writes `/etc/homelab-builder/archive-key.fpr` from the imported key through its
      `ExecStartPre=+` script. The package does not generate a key. A
      rebuild with no copy starts with a fresh key from
      `gpg --homedir /var/lib/homelab-signer/gnupg --batch --pinentry-mode loopback
      --passphrase "" --quick-generate-key "homelab archive signing key <homelab-archive@daniel-box>"
      rsa4096 sign never`, run as `homelab-signer`, which re-pins every host as a rotation does.
    - **To rotate it**, follow *Rotating the archive key, or recovering from a revoked one*
      in `docs/deploy/host-packages.md`. A rotation re-pins every host.
    - **When the builder's own package is broken.** The builder builds `homelab-daniel-box`,
      which carries the builder, so a broken version can stop the builds that would repair
      it. First try the repository's previous version: `sudo apt-get install
      homelab-daniel-box=<previous>`, where `apt-cache madison homelab-daniel-box` lists the
      versions the pool keeps. If that fails, build one package by hand. Set the hold with
      `sudo touch /etc/homelab-builder/hold`, check out the fix from master in a scratch
      directory, and run the builder's two steps as `homelab-builder`: render with
      `/usr/lib/homelab/bin/uv run --frozen --python <host_python_version> python
      scripts/validate/host_packages.py render --tree . --out <out>`, then build with
      `HOMELAB_VERSION=<version> /usr/lib/homelab/bin/nfpm package --config nfpm.yaml --packager
      deb --target <dir>/` inside `<out>/homelab-daniel-box`. Install the file with `sudo apt
      install ./<file>.deb`, then release the hold with `sudo rm /etc/homelab-builder/hold`.
   Source: `hosts/components/builder/CLAUDE.md` and `docs/deploy/host-packages.md`.

10. **The cluster age key.** A dedicated age keypair that decrypts only the cluster file
    (`secrets/cluster-vars.sops.env`) and the SOPS manifests under
    `secrets/cluster-manifests/`. It never decrypts `secrets/secrets.yml`. Its
    private half lives in the password manager, beside item 1, and in the Secret
    `flux-system/sops-age`. The cluster needs it only as that Secret: `kustomize-controller`
    reads `sops-age` to decrypt the cluster file into the Secret `homelab-cluster-vars`. A
    rebuilt cluster gets `sops-age` by hand from the password-manager copy
    (**operator-only**). No template renders it, and no runbook creates
    `homelab-cluster-vars`, which Flux regenerates on the first reconcile after `sops-age`
    exists.
    - **A lost key needs no recovery.** Replace it with *Rotating the cluster key* in
      `docs/deploy/secret-rotation.md`, from any host that decrypts `secrets.yml`. Every creation
      rule that covers a cluster file also lists the host recipients and item 1, so any of
      those keys regenerates the cluster files for the new recipient.
    - **A leaked key is not a lost key.** The rotation protects future revisions only,
      because git history and every published `sha-<sha>` artifact keep copies of the
      cluster file and of each cluster manifest, all encrypted to the old key. A suspected
      compromise also needs every key that `secrets/cluster-vars.source` lists rotated
      (**operator-only**) and its consumers redeployed. That list includes the keys the
      cluster manifests hold. *Rotating the cluster key* in `docs/deploy/secret-rotation.md` has
      the steps.
   Source: `docs/deploy/secret-rotation.md` (*Rotating the cluster key*)
   and `docs/adr/0022-the-cluster-decrypts-its-own-file-with-its-own-key.md`.

11. **daniel-server's host age key.** `/etc/homelab/age.key` (root, mode 0600) is the key
    `homelab-secrets.service` decrypts `secrets/hosts/daniel-server.sops.yaml` with. It
    is the same keypair that H4.2 copied from daniel-server's user-home key. The 2026-11-09
    ruling (#6643) retired the user-home copy, so the key now lives at this one path and
    decrypts only that host file. Its public half is the first recipient of the
    `^hosts/daniel-server\.sops\.yaml$` rule in `secrets/.sops.yaml`, and of no other
    rule. The recovery key (item 1) is a recipient of the host file, so it is the way back
    when the host loses the key.
    - **To restore it** onto a rebuilt daniel-server, place the recovery key (item 1) at
      `~ubuntu/.config/sops/age/keys.txt`, as item 7 describes, and copy that file to
      `/etc/homelab/age.key` (root, mode 0600), then delete the user-home copy. Or let
      the script create a fresh key at the second path (its step 3) and print the public key. Run
      it by [Rebuilding daniel-server](../deploy/host-packages.md#rebuilding-daniel-server), which
      copies the script and the keyring into one directory and sets the `K3S_URL` and `K3S_TOKEN`
      that the script needs. A fresh key then needs the recipient steps in the
      header of `secrets/.sops.yaml`, applied to `secrets/hosts/daniel-server.sops.yaml` only,
      from daniel-box or any host holding the recovery key, before the host decrypts
      anything.
    - **A lost or exposed key means rotating every value the host held**, not only re-keying
      the host. A re-key protects future revisions. Git history and every published
      package keep ciphertext encrypted to the old key. The rotation list is derived, not
      remembered: every value in every SOPS file whose creation rule in `secrets/.sops.yaml`
      lists the host's public key. To print the rules, take the public key from
      `age-keygen -y` on the surviving copy of the key, or from the first recipient of the
      host's own rule, and run, from the repo root:
      `uv run python -c 'import sys, yaml; [print(r["path_regex"]) for r in yaml.safe_load(open("secrets/.sops.yaml"))["creation_rules"] if sys.argv[1] in r["age"]]' <public key>`.
      For daniel-server the only rule is `secrets/hosts/daniel-server.sops.yaml`, so the list is
      every value in its host file. Past revisions in git history still wrap `secrets.yml` and
      the cluster files to the retired user-home key, so deleting that key's private half
      is what closes it. Rotate through `docs/deploy/secret-rotation.md`, then `host_secrets.py sync daniel-server`
      (**operator-only**) to refresh the host file's copies.
   Source: the header of `secrets/.sops.yaml`, and `hosts/bootstrap-host.sh` (step 3).
12. **daniel-pi's host age key.** `/etc/homelab/age.key` (root, mode 0600) on the Pi is the
    key `homelab-secrets.service` decrypts `secrets/hosts/daniel-pi.sops.yaml` with. The
    Pi generated it at `hosts/bootstrap-host.sh` step 3 on 2026-10-24, so it exists at one
    path on one machine and nowhere else. The Pi is a recipient of its own file only. Its
    public half appears in the `^hosts/daniel-pi\.sops\.yaml$` creation rule of
    `secrets/.sops.yaml`, beside daniel-box's key and the recovery key (item 1), and in no
    other rule. The file arrived with H4.5. Since then the key decrypts the two push tokens that
    the Pi's heartbeats load from `/run/credstore`, so a lost key costs those two values.
    - **To replace it** on a rebuilt Pi, follow *Scenario: daniel-pi must be rebuilt from a blank
      SD card*. `hosts/bootstrap-host.sh` step 3 creates a fresh key at the same path and prints
      the public key. No copy of the old key exists to restore. Add the new public key to the
      Pi's creation rule, and keep the old one until the rebuild is accepted, because the old
      SD card is the rollback. Then, on daniel-box or any host holding the recovery key (item
      1), run `sops updatekeys hosts/daniel-pi.sops.yaml` from `secrets/` and commit the
      result. The recovery key and daniel-box's key are recipients of the file, so either one
      decrypts it while the Pi has no working key.
    - **A lost SD card is a lost host key**, and a lost or exposed key means rotating every
      value the Pi's key decrypts. A re-key protects future revisions. Git history and every
      published package keep ciphertext encrypted to the old key. The rotation list is the
      one item 11 derives: every value in every SOPS file whose creation rule lists the Pi's
      public key. Take the public key from the rule, or from `age-keygen -y` on a surviving
      copy, and run item 11's command. For the Pi the only rule is
      `secrets/hosts/daniel-pi.sops.yaml`, so the list is every value in that file: the Pi
      package's `credentials:` and the outputs it renders. Rotate each through
      `docs/deploy/secret-rotation.md`, then `host_secrets.py sync daniel-pi` (**operator-only**)
      to refresh the host file's copies.
   Source: the header of `secrets/.sops.yaml`, and `hosts/bootstrap-host.sh` (step 3).

### The age keys

Each host holds up to two age keys, and they have different readers.

- **The host key, `/etc/homelab/age.key`.** `hosts/bootstrap-host.sh` (step 3) creates it on
  every host, and `homelab-secrets.service` decrypts the host's own SOPS file with it.
- **The operator's user-home key, `~/.config/sops/age/keys.txt`.** The operator's `sops`
  edits, the `add-secret` skill and the secret rotation timer read it. They decrypt `secrets/secrets.yml` and the cluster files.

The decision recorded with H7.24b on 2026-10-30, and the ruling of 2026-11-09 (#6643):

- **daniel-box keeps its user-home key.** The operator's `sops` edits, the `add-secret` skill
  and the rotation timer run there as the operator, and every one of them reads it.
- **daniel-server holds no user-home key.** H4.2 left a duplicate there. The operator ruled on
  2026-11-09 to retire it and to rely on the recovery key (item 1) for the case where
  daniel-box is dead. The key is deleted from the generic rule and both cluster rules of
  `secrets/.sops.yaml`, and the operator rotates `secrets.yml`, the cluster file and each
  cluster manifest with `sops rotate -i --rm-age <key>`. Then the operator removes
  `~/.config/sops/age/keys.txt` from daniel-server. The rotation and the removal are
  **operator-only**. daniel-server keeps its host key, `/etc/homelab/age.key` (item 11),
  which decrypts only `secrets/hosts/daniel-server.sops.yaml`.
- **daniel-pi holds no user-home key**, since 2026-10-03.
- **No script creates a user-home key.** The retired `sops_setup` role did. A new host needs
  only its host key, `/etc/homelab/age.key`, which step 3 of `hosts/bootstrap-host.sh`
  creates. A new host joins no rule that covers `secrets.yml`: *Adding a host* in
  [`docs/deploy/host-packages.md`](../deploy/host-packages.md#adding-a-host) gives it a
  creation rule for its own file only.
- **daniel-box's two keys are one keypair.** H6.2 copied its user-home key to
  `/etc/homelab/age.key`, so the public key that every rule names as daniel-box's opens both
  `secrets.yml` and `secrets/hosts/daniel-box.sops.yaml`.

#### Re-keying a rebuilt daniel-box

A rebuilt daniel-box with no copy of its old key gets a fresh one at script step 3. Until the
fresh key is a recipient, the host decrypts nothing: `homelab-secrets` cannot render
`/etc/rancher/k3s/etcd-s3.env` from its host file, and the operator cannot edit
`secrets.yml`. Every step below is **operator-only**. Do them between the two script runs of
[Rebuilding daniel-box](../deploy/host-packages.md#rebuilding-daniel-box). The second run builds
`homelab-daniel-box` from the clone, and that package carries the host file, so the clone must
already hold the re-keyed files.

1. Read the fresh public key, which script step 3 printed. To print it again, run
   `sudo age-keygen -y /etc/homelab/age.key`.
1. To decrypt without the old key, place the recovery key (kit item 1) at
   `~/.config/sops/age/keys.txt` on daniel-box, as item 7 describes.
1. In `secrets/.sops.yaml`, replace daniel-box's old public key with the fresh one in every
   rule that lists it. The old key is the second recipient of the generic rule. It appears in
   six rules:
    - the cluster file rule, `cluster-vars.sops.env`;
    - the cluster manifests rule, `cluster-manifests/<name>.sops.yaml`;
    - the per-host rules for `hosts/daniel-server.sops.yaml`, `hosts/daniel-pi.sops.yaml` and
      `hosts/daniel-box.sops.yaml`;
    - the generic rule, which covers `secrets.yml`.

    To list the rules from the file instead of from this page, run item 11's command with the
    old public key.
1. Get `sops`, which the host package installs only in the second script run. The
   `tools.sops.amd64` block of `hosts/packages/homelab-tools/package.yml` in the clone holds its
   `version`, `sha256` and `url`. Take the file from the kit, or download it from that URL with
   `{version}` filled in. A private temporary directory keeps the copy off `PATH`:

    ```bash
    sops_dir=$(mktemp -d)
    cp <kit-dir>/tools-cache/<sha256> "$sops_dir/sops"   # or: curl -fsSLo "$sops_dir/sops" <url>
    echo "<sha256>  $sops_dir/sops" | sha256sum -c --strict && chmod 0700 "$sops_dir/sops"
    ```

    Go on only when `sha256sum` prints `OK`, and use the same shell for the next step.
1. From `secrets/`, re-encrypt every file those rules cover, one command per file. `rotate`
   swaps the recipient and gives the file a new data key, as the header of
   `secrets/.sops.yaml` prescribes for removing a key:

    ```bash
    "$sops_dir/sops" rotate -i --add-age <fresh key> --rm-age <old key> secrets.yml
    "$sops_dir/sops" rotate -i --add-age <fresh key> --rm-age <old key> cluster-vars.sops.env
    "$sops_dir/sops" rotate -i --add-age <fresh key> --rm-age <old key> hosts/daniel-box.sops.yaml
    "$sops_dir/sops" rotate -i --add-age <fresh key> --rm-age <old key> hosts/daniel-pi.sops.yaml
    "$sops_dir/sops" rotate -i --add-age <fresh key> --rm-age <old key> hosts/daniel-server.sops.yaml
    ```

    Then run the same command once for each file in `secrets/cluster-manifests/`. `ls
    secrets/cluster-manifests secrets/hosts` lists the files, so a file added after this page
    was written is not missed. Then delete the copy with `rm -r "$sops_dir"`.
1. Commit `secrets/.sops.yaml` and the re-encrypted files, merge them through a PR, and pull
   the merge into the clone that the second script run builds from. With GitHub unreachable,
   commit in the clone and follow
   [Rebuilding with GitHub or GHCR unreachable](../deploy/host-packages.md#rebuilding-with-github-or-ghcr-unreachable).
1. To give the operator's `sops` its key back, overwrite the user-home file with a copy of the
   host key. The overwrite also removes the recovery key from daniel-box:

    ```bash
    sudo install -o ubuntu -g ubuntu -m 0600 /etc/homelab/age.key ~ubuntu/.config/sops/age/keys.txt
    ```

    After the second script run has installed `sops`, confirm it with the one-value decrypt in
    step 6 of *Annual drill*, never with a whole-file `sops -d`.

The old key's private half died with the old disk. Past revisions in git history still wrap
every file to it, so a disk that might be read by someone else is a leaked key, not a lost
one. Then every value in those files needs rotating, by item 11's *A lost or exposed key*.

### The offline vault export

The `vaultwarden-data` backup goes to R2, which carries no object lock (ADR 0007), and its
restore needs the cluster. The operator therefore keeps a password-protected export of the
vault outside the lab. *Scenario: the password vault is unreachable* imports it. This page does
not say where the export is kept. Every step is **operator-only**:

1. Every two weeks, and after any large change to the vault, log in to the Vaultwarden web
   vault and export the whole vault in the password-protected Bitwarden JSON format. Give the
   export a password of its own, not the master password, and keep that password with the
   kit values outside the vault.
1. Store the file in the operator's offline place, replacing the previous export once the new
   one is stored.
1. Check the new file: import it into a scratch Bitwarden-compatible vault, or confirm that the
   file opens as JSON with an `"encrypted": true` field and a non-zero size. Delete any scratch
   vault afterwards.

The export holds no attachments, so an attachment that matters needs its own copy outside the
vault.

## Rebuild a host, never restore a disk image

To bring a lost host back, rebuild it with `hosts/bootstrap-host.sh`. A whole-disk image
taken before that host moved to its package (ADR 0029) is not a supported restore path.

Such an image brings back the Ansible-era files, and nothing removes them. Reconcile reports
no drift for them. The files are:

- unit files under `/etc/systemd/system` that shadow the packaged units of the same name;
- crons and `/etc/cron.d` files that run beside the packaged timers;
- copies under `/usr/local/bin` that sit ahead of the packaged binaries on PATH, such as
  `sops`, `uv` and `vale`.

The entries that once removed these paths were deleted in [PR #9495](https://github.com/DanielH2018/server/pull/9495),
and `git grep 'legacy:' 3221ba11d^ -- hosts/components` lists them in that commit's
parent tree.

## What to do first, by scenario

### Scenario: total loss, from the kit alone

Every host is gone, and GitHub may be too. This list is the order from a blank machine to a
reconciled Flux, and each step links the page that holds its procedure. Every step is
**operator-only**.

1. On any working machine, clone the repo from the bundle (item 8), or from GitHub if it
   answers.
1. Place the recovery key (item 1) at `~/.config/sops/age/keys.txt`, as item 7 describes.
   Confirm it with the one-value decrypt in step 6 of *Annual drill*, never with a whole-file
   `sops -d`.
1. Rebuild daniel-box by
   [Rebuilding daniel-box](../deploy/host-packages.md#rebuilding-daniel-box) in `docs/deploy/host-packages.md`.
   With GitHub or GHCR unreachable, read
   [Rebuilding with GitHub or GHCR unreachable](../deploy/host-packages.md#rebuilding-with-github-or-ghcr-unreachable)
   first: `hosts/bootstrap-host.sh --offline` reads the kit's offline bootstrap files
   (item 8). That page's steps run in this order:
    1. `hosts/bootstrap-host.sh`, which installs the host package and the k3s binary;
    1. the server token (item 2) and the archive signing key (item 9);
    1. the etcd restore from the R2 snapshot (item 3), only when you want back the objects the
       repo does not declare. [The etcd restore doc](k3s-etcd-restore.md) says when that is.
       A restore needs the token;
    1. the first k3s start;
    1. Flux, by
       [Bootstrapping Flux on a rebuilt cluster](../deploy/flux-deploy-plane.md#bootstrapping-flux-on-a-rebuilt-cluster)
       in `docs/deploy/flux-deploy-plane.md`. That section owns the cluster's order from there: the
       cluster key's Secret (item 10), the Longhorn restores from B2 and R2 (item 4), and the
       root Kustomization last.
1. Rebuild daniel-server by
   [Rebuilding daniel-server](../deploy/host-packages.md#rebuilding-daniel-server), once daniel-box
   serves its package repository. The agent joins with the token (item 2).
1. Rebuild daniel-pi by *Scenario: daniel-pi must be rebuilt from a blank SD card* below.
1. Run the post-deploy setup in
   [§9 of the bring-up runbook](host-bring-up.md#9-post-deploy-setup-that-no-package-or-render-can-do).
   It needs a running cluster with its workloads applied, so it comes after the Flux step.
   `postflight.py` names each item still pending. A volume restored from Longhorn brings back
   its app's own keys and tokens, so it reports pending only the apps that started empty.
1. Point the router's WireGuard forward at the new daniel-box (item 6). Then refresh the
   kit (item 8) and run `recovery_kit.py record`, because the rebuilt hosts hold new keys.

### Scenario: daniel-box is dead, daniel-server survives

**daniel-server's disk holds a copy of the volumes, and that copy is usually newer than any
backup.** Longhorn keeps one replica of each volume on each node, some volumes have no backup at
all, and the weekly tier can be a week old. So the order is: restore the newest off-box etcd
snapshot, rejoin daniel-server as the agent, let Longhorn find the replicas on daniel-server's
disk, and restore from R2 or B2 only a volume that has no usable copy there. The snapshot comes
first because it holds the Longhorn objects that name each copy. A new cluster knows none of them.

**Nobody has rehearsed this order on the real servers**
([#12780](https://github.com/DanielH2018/server/issues/12780), which the operator closed as not
planned on 2026-12-22). That the volumes come back as they were is inferred, not proven. Two
parts have evidence:

- The monthly drill restores the snapshot in a guest, and a k3s agent joins the restored server
  under a name the snapshot does not hold
  ([the etcd restore doc](k3s-etcd-restore.md#the-full-drill-runs-monthly-in-a-throwaway-guest)).
  It does not cover daniel-server rejoining under its own name, or the Longhorn reattach.
- After both nodes went down together on 2026-10-05, Longhorn salvaged its volumes from the
  replicas on disk
  ([the cold-start record](longhorn-disaster-recovery.md#after-a-whole-cluster-cold-start-both-nodes-down-at-once)).
  daniel-box's own disk and etcd survived that outage.

The pages in `docs/recovery/drills/` cover restores from a backup and reverts to a snapshot. None
of them covers a rejoin or a reattach.

daniel-server cannot decrypt `secrets.yml` or the cluster files. Since the 2026-11-09 ruling
(#6643) its host key decrypts only `secrets/hosts/daniel-server.sops.yaml`, so this scenario needs
the recovery key (item 1).

Every step that writes is **operator-only**. An agent can run the reads.

1. Protect the copies. Do not reinstall daniel-server, do not run `hosts/bootstrap-host.sh` on it,
   and delete nothing under `/var/lib/longhorn` there. Do not delete its Node object, a Longhorn
   volume, a Replica or an Orphan in any step below until step 5 allows it.
1. Place the recovery key at `~/.config/sops/age/keys.txt` on the machine you work from, as
   item 7 describes. Bring up a replacement daniel-box by
   [Rebuilding daniel-box](../deploy/host-packages.md#rebuilding-daniel-box) in
   `docs/deploy/host-packages.md`. At its etcd step, restore the newest off-box snapshot by
   [Restoring](k3s-etcd-restore.md#restoring), which needs the cluster token (item 2). Then skip
   each step that page marks *On a new cluster only*. Without the old
   node's age key, the script's step 3 creates a fresh one. *Re-keying a rebuilt daniel-box*
   under *The age keys* names every rule and file the fresh key joins, and when to do it.
   Delete the recovery key from any other machine once the new daniel-box decrypts on its own.
1. Rejoin daniel-server with the agent commands under *daniel-server (the agent) must then rejoin*
   in [Restoring](k3s-etcd-restore.md#restoring). They remove the agent's old client certificates and
   leave its disk alone. `kubectl get nodes` must then show both nodes Ready.
1. Let Longhorn find the replicas. Wait until
   `kubectl -n longhorn-system get nodes.longhorn.io daniel-server` reads Ready, then read the
   volumes with `kubectl -n longhorn-system get volumes.longhorn.io`. The replicas on the dead
   daniel-box are gone, so expect a volume that came back to read `degraded`, not `healthy`,
   until Longhorn builds its second replica on the new daniel-box.
1. For each volume that stays `faulted`, follow
   [Does daniel-server hold a usable copy?](longhorn-disaster-recovery.md#does-daniel-server-hold-a-usable-copy).
   Restore a volume from R2 or B2 only when that section says no usable copy is left. A volume
   with no usable copy and no backup is rebuilt, not restored. That section also has the command
   that lists the volumes with no backup.
1. Check Flux. The snapshot holds its controllers and objects, so it follows `prod` again without
   the bootstrap. [After the restore](k3s-etcd-restore.md#after-the-restore) has the checks.
1. Verify with `probe.py targets` and `probe.py health <svc>`.

**When no snapshot can be restored**, because the token is lost or R2 and the disk hold no usable
snapshot, bring up a new cluster by
[Bootstrapping Flux on a rebuilt cluster](../deploy/flux-deploy-plane.md#bootstrapping-flux-on-a-rebuilt-cluster).
That section owns the order: the Flux install, the plumbing tags, the Longhorn restores from R2
and B2, and the root Kustomization last. The new cluster does not know the replicas on
daniel-server's disk, but the data is still there. Keep every directory under
`/var/lib/longhorn/replicas` on daniel-server until each volume is back. For a volume with no
backup, Longhorn documents how to
[export a volume from one replica directory](https://longhorn.io/docs/1.13.0/advanced-resources/data-recovery/export-from-replica/).
Nobody has tried that here.

### Scenario: daniel-server is dead, daniel-box survives

daniel-box holds the control plane, etcd and its own SOPS key, so the cluster stays up and
needs no restore. The home-critical chain is pinned to `k8s_primary_node` (daniel-box), so it
keeps running. What breaks is every workload that was on daniel-server.

Placement moves between deploys, so read it rather than trusting a list. From daniel-box:
`kubectl get pods -A -o wide --field-selector spec.nodeName=daniel-server`.

What happens without any action:

- **Stateless pods reschedule on their own.** The node controller marks daniel-server
  unreachable after about 50 s, and each pod's default `node.kubernetes.io/unreachable`
  toleration expires 300 s later. The pods then start on daniel-box.
- **CoreDNS keeps serving.** It runs two replicas, one per node. The daniel-box replica
  answers while daniel-server is down. The replacement for the lost pod stays Pending, because
  the hostname spread (`DoNotSchedule`) allows one replica per node. It starts when
  daniel-server returns. DNS errors in this window are not expected, so investigate them.
- **Pods with a Longhorn RWO volume stay Terminating.** Longhorn's
  `node-down-pod-deletion-policy` is `do-nothing`, and the `DECIDED:` comment on
  `k3s_longhorn_node_down_pod_deletion_policy` in `k8s/roles/longhorn/defaults/main.yml`
  says why. Their volumes stay attached to the dead node until step 2 below.
- **`nut` cannot move.** It is pinned to daniel-server because the UPS is USB-attached there.
  While daniel-server is down, daniel-box gets no power-loss shutdown signal and runs to battery
  end on a power cut.

Steps:

1. Confirm daniel-server is down rather than cut off. Check its console or power. If it is
   still running but unreachable from daniel-box, fix the network instead: step 2 would start a
   second copy of each stateful pod against the other replica.
2. Shed load first, per *one node is down and the survivor runs short of memory* below.
   daniel-box does not have the memory for daniel-server's whole load.
3. Force-delete each stuck pod that you still need, using the k3s admin kubeconfig, because plain
   `kubectl` is read-only: `sudo k3s kubectl -n <ns> delete pod <pod> --force --grace-period=0`.
   The replacement can then report a Multi-Attach error for up to about 6 minutes, until
   Kubernetes force-detaches the volume from the dead node. That wait is expected. Longhorn
   then attaches the volume on daniel-box from its local replica.
4. Verify with `probe.py targets` and `probe.py health <svc>` for each service you brought back.
5. To replace a daniel-server that cannot come back, follow
   [Rebuilding a cluster node](../deploy/host-packages.md#rebuilding-a-cluster-node) in
   `docs/deploy/host-packages.md`. `homelab-daniel-server` ships the agent's firewall rules, its Longhorn
   prerequisites and the static LAN address, and *Rebuilding daniel-server* reboots before it starts
   the agent so that the address is live. The Ubuntu installer creates the node's one LVM volume,
   and *Preparing the installer on either node* grows it. No drill has run this procedure on hardware. Once
   daniel-server is back, Longhorn rebuilds its replicas from daniel-box. Bring back each shed
   service by the shed scenario's step 4, below: it reads `DEPLOY_HOLD` first, then resumes
   each flux-owned service. The rescheduled pods stay on daniel-box until their next rollout.

### Scenario: daniel-pi must be rebuilt from a blank SD card

Every step is **operator-only**, except that an agent can run the reads in step 11. The operator
works at the Pi's console and on daniel-box. These steps have never run on hardware (*Documented
vs drilled*). The break-glass kit holds no copy of the Pi's SSH host keys or age key (item 12),
so the rebuild creates both and the repo gains two commits: the recipient and the host-key pin.

Check these before you start:

- A client connects from outside the LAN through the cluster's wg-easy on `51820/udp` (item 6).
  The Pi's wg-easy is down for the whole rebuild.
- The old SD card is out of the Pi and kept unchanged, because it is the rollback.
- The Pi is on Ethernet, because script step 4 masks `wpa_supplicant.service`.
- daniel-box's host-package repository answers. Script step 5 installs from it and exits 1 when
  it cannot. A rerun continues, because each script step is idempotent.
- `pi-peer-backup-data` is on the cluster. After a cluster loss, restore it first by
  `docs/recovery/longhorn-disaster-recovery.md`.

While the Pi is down, `pi-peer-backup`'s nightly run reports down, and a promotion that changes
that role fails its `pi-peer-backup-verify` gate.

1. To name the host, flash stock Ubuntu 26.04 for Raspberry Pi and edit `user-data` on the card's
    boot partition before first boot. The script refuses the image's default hostname, `ubuntu`.
    The script's step 5 also turns off SSH passwords, so add the operator's key here.

    ```yaml
    hostname: daniel-pi
    ssh_authorized_keys:
      - <the operator's public key>
    ```

2. Copy `hosts/bootstrap-host.sh` and `hosts/keys/homelab-archive-keyring.gpg` from a clone or
    the item 8 bundle onto the boot partition. Both files are public.
3. Boot the Pi and log in at the console. Wait for cloud-init, because the script's `apt-get`
    calls need the lock cloud-init holds on first boot.

    ```bash
    cloud-init status --wait
    hostname -I
    ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
    ```

    Write down the fingerprint the last line prints, because step 6 compares it. The address must equal `server_ip` in `hosts/daniel-pi/vars.yml`. No package
    pins the address, so correct the router's DHCP reservation if it differs.
4. To create the age key and run the one-time host steps, run the script through `sh`, because
    the boot partition is FAT. It prints the new public key.

    ```bash
    sudo sh /boot/firmware/bootstrap-host.sh daniel-pi --until 4
    ```

    Script step 3 installs `age`. Its `apt-get update` can take up to an hour on this board,
    because `appstream`'s apt hook runs until script step 4 purges the package. Script step 4
    also creates the `ssh-users` group and adds `ubuntu`, because the package's
    `AllowGroups ssh-users` otherwise locks out `ubuntu` and `pi-peer-backup`.

5. To let the first package decrypt its secrets, add the new key to the
    `^hosts/daniel-pi\.sops\.yaml$` rule in `secrets/.sops.yaml`, **without removing the old
    key**. `compose-run` refuses to start the project without `compose.env`, and
    `homelab-secrets` cannot write that file until the package carries ciphertext for this key.
    On daniel-box, run the re-encrypt from `secrets/`, commit, and merge through a PR. The merged
    PR's host wait does not settle until step 10.

    ```bash
    sops updatekeys hosts/daniel-pi.sops.yaml
    ```

    Wait until `uv run python scripts/diagnostics/probe.py builder` lists a `homelab-daniel-pi`
    version built from that merge.
6. To restore the WireGuard keys, first create the directories on the Pi. The first line runs as
    `ubuntu`, because `systemd-tmpfiles` refuses a parent that `ubuntu` does not own.

    ```bash
    install -d /home/ubuntu/server/containers/wg-easy
    sudo install -d -o root -g root -m 0755 /home/ubuntu/server/containers/wg-easy/config
    ```

    Then trust the Pi's new SSH host key on daniel-box, because the copy sends client private
    keys over this connection. The `pi-ssh-name` component pins the old key in
    `/etc/ssh/ssh_known_hosts`, and `ssh` refuses a changed key without asking, so this step
    trusts the new key in your own `known_hosts` only. Run `ssh-keygen -R` once for `daniel-pi`
    and once for the inventory's `server_ip`. Then run
    `ssh -o GlobalKnownHostsFile=/dev/null daniel-pi true`, and answer `yes` only when the
    `ED25519` fingerprint it shows equals the one from step 3. If they differ, stop: something
    other than the rebuilt Pi answered.

    Then copy `wg0.conf`, `wg0.json` and `wg-easy.db` from daniel-box, outside the 23:00 window of
    the `pi-peer-backup` CronJob. The Pi runs wg-easy v15, which keeps its peers and settings in
    `wg-easy.db`. The pipe writes no client private key to daniel-box's disk.

    ```bash
    image=$(sudo k3s kubectl -n homelab get cronjob pi-peer-backup \
        -o jsonpath='{.spec.jobTemplate.spec.template.spec.containers[0].image}')
    sudo k3s kubectl -n homelab apply -f - << EOF
    apiVersion: v1
    kind: Pod
    metadata:
      name: wg-easy-restore
    spec:
      restartPolicy: Never
      securityContext: {runAsUser: 1000, runAsGroup: 1000, fsGroup: 1000}
      containers:
        - name: restore
          image: $image
          command: [sleep, "3600"]
          volumeMounts: [{name: data, mountPath: /data}]
      volumes:
        - name: data
          persistentVolumeClaim: {claimName: pi-peer-backup-data}
    EOF
    sudo k3s kubectl -n homelab wait --for=condition=Ready pod/wg-easy-restore --timeout=300s
    sudo k3s kubectl -n homelab exec wg-easy-restore -- ls -l --full-time /data/peers
    ```

    Read the listing before you copy:

    - **`wg-easy.db` is there and not empty.** Run the copy below as written. It names each file,
      so a missing one makes `tar` fail and tells you the restore is incomplete. Do not archive
      the directory itself, because its mode would replace the mode of the Pi's directory.
    - **The listing also shows `wg-easy.db-wal`.** Add that name to the `tar` only when its time
      is not older than the database's. The nightly pull never deletes a file, so an older one is
      left from an earlier night and does not belong to this database.
    - **`wg-easy.db` is missing or empty.** Remove its name from the `tar`, copy the other two
      files, and follow *A backup with no database* at the end of step 8.

    ```bash
    set -o pipefail
    sudo k3s kubectl -n homelab exec wg-easy-restore -- \
        tar -C /data/peers -cf - wg0.conf wg0.json wg-easy.db |
        ssh daniel-pi \
        'sudo tar -C /home/ubuntu/server/containers/wg-easy/config --no-same-owner -xf -'
    echo "copy exit: $?"
    sudo k3s kubectl -n homelab delete pod wg-easy-restore
    ```

    Go on only when the copy's exit code is 0.

7. To install the packages and write the first integrity baselines, run the whole script. It
    takes over an hour on this board. When it stops, read the reason on stderr, fix the cause, and
    run the same command again. A rerun resumes an unfinished baseline.

    ```bash
    sudo sh /boot/firmware/bootstrap-host.sh daniel-pi
    ```

8. To start the Compose project and move `/var/log` to RAM, reboot the Pi. Script step 6 only
    installs the Docker engine, and `log2ram` mounts only at boot. After the reboot, check each:

    ```bash
    findmnt /var/log
    ls /var/lib/rkhunter/db/rkhunter.dat
    systemctl is-active homelab-compose.service
    sudo docker ps
    ```

    `findmnt` shows a tmpfs, `ls` finds the rkhunter database, `systemctl is-active` prints
    `active`, and `docker ps` lists `wg-easy`, `autoheal` and
    `docker-proxy-lifecycle` running.
    The Pi runs no AIDE (#8084), so a rebuilt Pi has no `aide.db` and no mask on
    `dailyaidecheck.timer`.

    **A backup with no database.** Skip this when step 6 copied `wg-easy.db`. Without it, wg-easy
    starts with no peers and shows its setup wizard:

    1. From the LAN, open the Pi's admin UI at `http://<server_ip>:51821` and run the setup
        wizard. Choose to import an existing configuration, and give it the backup's `wg0.json`,
        which step 6 put in the Pi's `config/` directory. The wizard is the only import path for
        that file. Give `51822` as the port clients dial.
    1. In the Admin Panel, under *Interface*, set the interface port to 51822. The wizard leaves
        it at 51820, and no peer can handshake until it matches the port the container publishes.
    1. Compare the peers the UI lists with the clients you expect. A peer added after the move to
        v15 is in no `wg0.json`, so create it again.
9. To re-pin the host key, write the key fields of
    `ssh daniel-pi cat /etc/ssh/ssh_host_ed25519_key.pub` to
    `ssh_host_ed25519_key` in `hosts/daniel-pi/vars.yml`, with the fingerprint in the
    comment above it. That value is the repo's one copy of the key. Merge it through a PR.
    `promote` applies the new `pi-peer-backup-ssh` Secret, and the next host package update on daniel-box and
    daniel-server ships the new `/etc/ssh/ssh_known_hosts`. Each other account that has the
    old key in its `known_hosts`, such as the agent user, needs the same `ssh-keygen -R`.
10. To make the Pi report the applied version, start the updater on the Pi. Only the updater
    writes `homelab_host_applied_info`, and its poll starts it only for a newer publish.

    ```bash
    sudo systemctl start homelab-updater.service
    ```

    When it fails or logs a hold, read `journalctl -u homelab-updater -u homelab-reconcile`, fix
    the cause, and run `sudo /usr/lib/homelab/homelab-updater --clear-hold --install-newest`.
11. To accept the rebuild, run these reads on daniel-box. An agent can run them.

    ```bash
    uv run python scripts/diagnostics/probe.py metric 'homelab_host_applied_info{host="daniel-pi"}'
    uv run python scripts/diagnostics/probe.py metric 'node_textfile_scrape_error{job="node-pi"}'
    uv run python scripts/diagnostics/probe.py targets --pi
    ```

    The first must name the version that `dpkg-query -W homelab-daniel-pi` prints on the Pi, and
    the second must read 0. A landing's host wait reads the first series, so a Pi that cannot
    write its textfile directory leaves every later host landing waiting.

    Then prove the two remaining paths, which are **operator-only**. To prove the peer backup, run
    `sudo k3s kubectl -n homelab create job ppb-manual --from=cronjob/pi-peer-backup` on
    daniel-box, and read its verdict with
    `uv run python scripts/diagnostics/probe.py loki-query '{container="pi-peer-backup"}'`. Delete
    the job afterwards. To prove WireGuard, follow steps 5 to 7 of *Access-path proof after the
    install* in `docs/edge/wireguard-private-homelab-access.md`, with a client config from before the
    rebuild.
12. To retire the old key after acceptance, remove it from the Pi's creation rule, run step 5's
    `sops updatekeys`, and merge through a PR. Item 12 says when a lost or exposed card also
    means rotating the file's values.

To roll back at any step before step 12, put the old SD card back in the Pi and revert the
host-key pin commit if step 9 merged one. The old age key stays a recipient until step 12, so the
old card still decrypts the next package. Leave the recipient commit in place until the next
rebuild.

### Scenario: one node is down and the survivor runs short of memory

k3s reschedules the lost node's pods onto the survivor, which may not hold every workload.
The home-critical chain is pinned to `k8s_primary_node`, so it stays Pending while
daniel-box is down, whatever this step frees.

Every step below is **operator-only**. Each needs the k3s admin kubeconfig or a write to the
`DEPLOY_HOLD` repository variable, and an agent session has neither. A flux-owned service
needs more than a scale: Flux's drift correction restores the rendered `replicas`, and no
local script applies a k8s workload, because `promote` and Flux do. So a flux-owned service is
suspended before it is scaled and resumed rather than redeployed.

1. Print the shed set: `uv run python scripts/diagnostics/probe.py shed-set`. It lists the
   Deployments and StatefulSets of every service with no `tier:` in `containers_list`. Every
   tiered service is left off it, and so is the cluster plumbing that
   `scripts/renderer/template_filters/service_tier.py:NEVER_SHED` names. Every k8s service is flux-owned,
   so for each one it also prints the suspend and resume commands used below.
2. If the set holds a flux-owned service, set the promotion hold first:
   `gh variable set DEPLOY_HOLD --body <reason> -R DanielH2018/server`. Note the reason you
   set. A hand suspend is not in `digests.json`, so when a suspended tag is in a later
   revision's changed set, `promote`'s `verify` would wait on it until it timed out.
    - **When GitHub cannot be reached**, skip this step and record the reason and the time in
      a local file on daniel-box. Step 3 needs only the LAN, so it runs as written. Once the
      WAN returns, run this step's `gh variable set DEPLOY_HOLD` first, before any resume and
      before step 4, because a queued `promote` run can start as soon as GitHub answers.
3. For each flux-owned service in the set, suspend its tag, then scale it to zero. Use the
   field manager `homelab-operator`, so Flux leaves the field alone:

    ```bash
    sudo k3s kubectl -n flux-system patch kustomization <tag> --type merge \
      --field-manager=homelab-operator -p '{"spec":{"suspend":true}}'
    ```

   A suspend frees the reconcile worker that the tag holds only when that worker's current
   wait ends, which can take up to the tag's `timeout`. Start with the largest, and use the k3s
   admin kubeconfig, because plain `kubectl` on daniel-box is read-only.
4. Once the node is back, and before any resume, read the hold with
   `gh variable get DEPLOY_HOLD -R DanielH2018/server` and compare it with step 2's reason.
   Step 2 does not stop a `promote` run that was already past `decide`, because `decide`
   reads the hold only before it moves `prod`. If that run's `verify` failed, it wrote its
   revision's SHA over the reason, and it may have reset `prod` to `last-good`. A reset moves
   every tag that is not suspended to `last-good` at once, and each suspended tag applies `last-good`
   when it resumes.
    - **The hold names a SHA.** It records a failed revision, so do not clear it here. Work
      it by the revert runbook's *Choosing the branch* in `docs/recovery/drills/volume-snapshot-drills.md`,
      and resume the shed tags after that branch's own resume step; the branch's last step
      clears the hold. A hold the revert runbook does not cover, one that names no
      `stateful=` roles, is worked by `docs/deploy/flux-deploy-plane.md`'s *Verification* instead,
      then resume as below.
    - **The hold still reads step 2's reason.** Resume each suspended tag with the same patch
      and `false`:

        ```bash
        sudo k3s kubectl -n flux-system patch kustomization <tag> --type merge \
          --field-manager=homelab-operator -p '{"spec":{"suspend":false}}'
        ```

      Flux's next reconcile restores the rendered replica count. Wait until each tag reads
      Ready, then clear the hold with
      `gh variable set DEPLOY_HOLD --body none -R DanielH2018/server`.

### Scenario: a planned shutdown of the whole lab

This scenario powers off both k3s nodes for work on the power, the hardware or the building.
Every step that writes is **operator-only**, and an agent can run every read. No planned
shutdown has run by these steps (*Documented vs drilled*). Each step names the code it comes
from, and an unproved step says so.

Two paths in the tree already stop the whole cluster, and both stop the two nodes together:

- **The weekly reboot.** `hosts/components/host-maintenance/templates/homelab-reboot.j2` runs
  on every host at the slot the `weekly_reboot_*` keys in `estate/vars.yml` set, and schedules
  `shutdown -r` a few minutes later.
- **The UPS chain.** Once the UPS has run on battery for `nut_onbatt_shutdown_delay`
  (`k8s/roles/nut/defaults/main.yml`), or reports a low battery, whichever comes first, the
  `nut` pod raises a forced shutdown. Then the `nut-secondary` component's `upsmon` on each node runs `systemctl poweroff` within
  seconds of the other. `k8s/roles/nut/CLAUDE.md` holds the sequence, its drill, and the
  reason the chain does not stagger the two nodes.

This scenario follows the same order, and never stops one node before the other. kubelet's
graceful node shutdown stops a node's pods before the node goes down, and their controllers
start the replacements on the node that is still running. On 2026-12-15 daniel-server stopped
first and its pods moved to daniel-box. daniel-box lost power seconds after it pulled their
images, and four of those images came back damaged (*Images damaged by the power loss*, below).

**Pick the slot.** Alertmanager's `weekly-reboot` mute covers only the weekly reboot's own
minutes. It opens `weekly_reboot_mute_lead_minutes` before the slot and closes
`weekly_reboot_shutdown_delay_minutes` plus `weekly_reboot_mute_recovery_minutes` after it,
all three in `estate/vars.yml`. Alertmanager runs in the cluster, so it sends nothing while the
nodes are off. The alerts the return raises page on Discord unless the nodes come back inside
that mute. `promote`'s deferral window (`scripts/deploy_tools/promotion_window.py:window`) is
wider, but step 1's hold covers promotion in any slot.

Do not power the nodes back on shortly before the weekly reboot's slot.
`homelab-reboot.timer` would then reboot both nodes in the middle of the Longhorn salvage.

In any slot, three pagers fire from outside the cluster:

- Healthchecks.io pages once the `Watchdog` alert stops arriving, because no mute covers the
  Watchdog route.
- The Uptime Robot monitors page for every public name.
- A shutdown that spans the weekly reboot's slot misses each node's `weekly-reboot-<host>`
  ping, and Healthchecks.io pages for each.

Pausing those checks is the operator's choice, and this page has not tested it.

1. Set the promotion hold:
   `gh variable set DEPLOY_HOLD --body <reason> -R DanielH2018/server`. Note the reason you
   set. `promote` reads the hold in `decide`, so no promotion moves `prod` while the nodes are
   down or coming back. Inside the weekly reboot's window `promote` defers anyway, but the hold
   still covers an outage that runs past the window's end. The hold comes before the checks, so
   that no promotion starts after a check has passed.
2. Check that nothing is mid-change. Each check is a read. When one finds work in flight, wait
   and repeat it.
    - `uv run python scripts/diagnostics/probe.py landing` prints no `In flight:` section, no
      `Landing queue:` section and no `error:` line. Read the output and not the exit code: the
      probe exits 1 for the hold you set, and its exit code never counts a landing in flight.
    - `gh run list -R DanielH2018/server --workflow promote.yml -L 20 --json status,url -q
      '.[] | select(.status != "completed")'` prints nothing, so no run of the promote workflow
      is queued or in progress. The landing probe does not list those runs.
    - `kubectl -n longhorn-system get volumes.longhorn.io` shows every attached volume's
      robustness as `healthy`, not `degraded`. The UPS drill states the same precondition. A
      volume that goes down degraded has one replica fewer to salvage from.
    - `ls /run/homelab/validate-failed` reports no such file on daniel-box, and
      `ssh daniel-server ls /run/homelab/validate-failed` reports the same. `homelab-reboot`
      refuses while that flag exists, because the host would boot into a config that failed
      its validation. A power-off boots into the same config.
    - `systemd-inhibit --list` names a `kubelet` lock on `shutdown` in `delay` mode, on each
      node. Without that lock, a shutdown logs Longhorn's iSCSI sessions out under mounted
      filesystems. The comment on `k3s_graceful_shutdown` in
      `hosts/components/k3s-server/defaults/main.yml` explains it.
3. To stop daniel-pi waking the nodes while you work, set its wake hold:
   `ssh daniel-pi /usr/lib/homelab/pi-power-wake hold`. It prints `held since` and the time.
   Without the hold, work that also cuts the bedroom's power can look like an outage to the Pi.
4. Power both nodes off at the same moment. Open a terminal on each, then run
   `sudo systemctl poweroff` on daniel-box and on daniel-server within a few seconds of each
   other. Each power-off waits on kubelet's delay lock, as the weekly reboot does, so a node
   takes up to that lock's length to stop. **Unverified:** the weekly reboot proves a
   simultaneous `shutdown -r` every week, never a power-off. The UPS chain's drill,
   `sudo k3s kubectl -n homelab exec deploy/nut -- upsmon -c fsd`, reaches the same end
   through `upsmon`. It ran once, on 2026-11-08
   ([#7415](https://github.com/DanielH2018/server/issues/7415)): both hosts powered off,
   and neither returned until #7628's firmware change, which no run has re-proved.
5. daniel-pi is not a k3s node, and the UPS chain does not arm it. This scenario leaves it
   running, and its wg-easy stays a way in from outside the LAN while the cluster is off.
6. When the power comes back, follow the next scenario. Its last two steps clear the promotion
   hold and the wake hold.

### Scenario: power returns after both nodes went down

This checklist follows a power cut, the UPS chain's power-off, or a planned shutdown. k3s and
Longhorn recover a whole-cluster cold start on their own, so most steps are reads, and an
agent can run every one of them. The three writes are **operator-only**: the damaged-image fix
and the clears of the promotion hold and the wake hold.

**After a power cut, daniel-pi wakes the nodes.** When mains returns before the UPS battery is
empty, nothing in the nodes starts them again. `pi-power-wake` on daniel-pi
(`hosts/components/pi-power-wake/CLAUDE.md`) watches a wall-powered device with no battery. Once
it has answered for 5 minutes, the Pi sends each node a wake packet. It sends one more, 10 minutes
later, to a node that is still down. So wait 20 minutes after mains returns, then press the power
button of a node that is still off. `ssh daniel-pi /usr/lib/homelab/pi-power-wake status` prints
what the Pi recorded and sent. The Pi wakes nothing in these cases:

- The wake hold is set.
- The nodes went down less than 4 minutes into the outage.
- The nodes were powered off by hand, with no outage in the half hour before.
- The outage began more than a day ago.
- The Pi restarted before the nodes went down, or it restarted later and has no time from NTP.
- The device it watches is off the LAN.

1. Power on both nodes together, as the weekly reboot brings them back. daniel-server's k3s
   agent waits for the server on daniel-box. While one node stays down and the other runs, the
   node controller marks the down node unreachable and moves its pods onto the survivor,
   which may not have the memory for them (*one node is down and the survivor runs short of
   memory*).
2. Read the firing alerts before anything else:
   `uv run python scripts/diagnostics/probe.py monitors`. Then ping daniel-server from
   daniel-box. On 2026-11-20 `WiredLinkDown` named the cause, a cable in the wrong port, while
   an hour went on Longhorn faults. Longhorn turns a slow link between the nodes into I/O
   errors that look like disk failures, so check the network before the disks. After a full
   power cycle a rule can fire about 20 minutes late, because Prometheus recovers its own
   storage first. Read the alerts again after that.
3. Wait for Longhorn to salvage its volumes. A cold start fails every replica of every
   attached volume, and Longhorn auto-salvages them. Once it is done,
   `kubectl -n longhorn-system get volumes.longhorn.io` shows each volume as `healthy`. Then
   follow `docs/recovery/longhorn-disaster-recovery.md`'s *After a whole-cluster cold start
   (both nodes down at once)*, which finds the weekly backups the outage skipped.
4. Look for pods that crash-loop:
   `kubectl get pods -A | grep -E 'CrashLoopBackOff|Error'`. A container that fails on a file
   it should hold, such as a config section that is missing, `exec format error`, or exit 0
   with no output, may run an image the power loss damaged. Work it by *Images damaged by the
   power loss*, below.
5. Verify the cluster: `uv run python scripts/diagnostics/probe.py flux`, then
   `probe.py targets`, then `probe.py health <svc>` for each service that crashed.
6. If a planned shutdown set `DEPLOY_HOLD`, read it before you clear it:
   `gh variable get DEPLOY_HOLD -R DanielH2018/server`.
    - **The hold still reads the reason you set.** Clear it with
      `gh variable set DEPLOY_HOLD --body none -R DanielH2018/server`.
    - **The hold names a SHA.** A promotion failed while the nodes were down or booting, so
      do not clear it here. Work it by step 4 of *one node is down and the survivor runs short
      of memory*.
7. If a planned shutdown set the wake hold, clear it once both nodes are up:
   `ssh daniel-pi /usr/lib/homelab/pi-power-wake release`. `PiPowerWakeHeld` fires for a hold that
   is more than a day old.

#### Images damaged by the power loss

A node that loses power seconds after it pulls an image can boot with that image damaged.
On 2026-12-15 daniel-server stopped first, and its pods moved to daniel-box. daniel-box pulled
their images at 15:39:40-44 UTC, and the last line of its journal for that boot is at
15:39:37. After boot, four of those pods failed:

- bento-pdf: `no "events" section`
- karakeep-chrome: `exec format error`
- homepage and airflow-dag-processor: exit 0, with no output

The same Airflow digest ran on daniel-server without a fault. The likely cause is layers that
containerd recorded as unpacked before their contents reached the disk. That cause is
inferred from the timing, and nobody read the files on disk. A re-pull does not repair it,
because containerd reuses the layers it recorded.

To confirm the cause, compare when the node pulled the image with the end of the previous
boot. `journalctl -b -1 -n 1` on that node prints the last journal line before the power loss.
containerd's own log on the node,
`/var/lib/rancher/k3s/agent/containerd/containerd.log`, may record each pull, and only root
can read it. A pull after the last journal line, or within seconds before it, points at this
cause.

The fix is **operator-only**, on the node that holds the damaged image:

1. Delete each failing pod, so no container holds the image:
   `sudo k3s kubectl -n <ns> delete pod <pod>`.
2. On that node, remove the image: `sudo k3s crictl rmi <image>`. The next pod that runs
   there pulls the image fresh.

On 2026-12-15 the operator ran both steps, and every replacement pod recovered. Those
replacements ran on daniel-server, so a fresh pull on daniel-box after the `rmi` is untested.

### Scenario: Longhorn backups must stop and the disarm PR cannot reach the cluster

The normal lever is a PR that sets `k3s_longhorn_backup_armed: false` (or
`k3s_longhorn_r2_armed: false`) in `k8s/roles/longhorn-backup/defaults/main.yml`. Promote
applies it like any revision, and a failed revision never resets across it, because
`longhorn-backup` is forward-only. Three cases defeat that path: `DEPLOY_HOLD` holds a value other
than `none`, a transaction-cap spiral outruns a merge, and `longhorn` is not Ready, so the
`longhorn-backup` Kustomization applies nothing. For those, every step below is
**operator-only**:

1. Annotate both BackupTargets, so `kustomize-controller` skips them:
   `sudo k3s kubectl -n longhorn-system annotate backuptargets.longhorn.io/default backuptargets.longhorn.io/r2 kustomize.toolkit.fluxcd.io/reconcile=disabled`.
2. Patch each `backupTargetURL` blank:
   `sudo k3s kubectl -n longhorn-system patch backuptargets.longhorn.io/default --type merge -p '{"spec":{"backupTargetURL":""}}'`,
   then the same for `backuptargets.longhorn.io/r2`.
3. Land the disarm PR, then clear the hold:
   `gh variable set DEPLOY_HOLD --body none -R DanielH2018/server`.
4. Wait until `longhorn-backup`'s `status.lastAppliedOriginRevision` names the disarm commit or a
   descendant of it. Read the revision with
   `sudo k3s kubectl -n flux-system get kustomization longhorn-backup -o jsonpath='{.status.lastAppliedOriginRevision}'`,
   which prints `master@sha1:<sha>`, and check it with
   `git merge-base --is-ancestor <disarm-sha> <sha>`. Only then remove the annotation from
   each target:
   `sudo k3s kubectl -n longhorn-system annotate backuptargets.longhorn.io/default backuptargets.longhorn.io/r2 kustomize.toolkit.fluxcd.io/reconcile-`.
   `prod` carrying the disarm is not enough, because the tag applies nothing while `longhorn` is
   not Ready. Removing the annotation earlier lets Flux restore the armed URL from the
   repository.

Until step 4, the backup-health monitor reads each annotated target as a problem, and
`probe.py health longhorn-backup` fails and names it. A forgotten break-glass therefore cannot sit
behind a green monitor. `docs/adr/0007-backup-tiering-r2-daily-b2-weekly.md` records the choice.

### Scenario: a backup store was deleted or emptied

This scenario starts when the B2 weekly bucket (`daniel-server-kopia`) or the R2 bucket
lists no backups: a leaked key, a prune bug or a mistaken command removed them. It ends at a
Longhorn restore or an etcd restore from what survived. Every step is **operator-only**,
because no session holds a credential that can read versions, change a bucket or revoke a
key. No part of it has been drilled.

What survives depends on the locks
[ADR-0041](../adr/0041-b2-weekly-and-r2-etcd-snapshots-are-locked.md) sets.
The operator applies them by hand, in
[Bucket immutability](../adr/background/longhorn-backup-tiering.md#bucket-immutability-adr-0041) steps 2, 2b and 3
([#9699](https://github.com/DanielH2018/server/issues/9699)), so check that they exist
before you count on them:

- **B2.** In the Backblaze console, the bucket's settings show *Object Lock: Enabled* and no
  default retention. The daily sweep sets a 7-day governance retention on every current
  Longhorn object, so a version is locked from the first 07:30 UTC sweep after its upload. A
  version uploaded since the last sweep is not locked. To see a version's lock, run
  `b2 file info b2id://<fileId>` and read `fileRetention`. A delete that names no version
  only writes a hide marker over a locked version, and a delete of the version itself is
  refused.
- **B2, even without a lock.** The bucket's lifecycle rule, `daysFromHidingToDeleting: 7`,
  keeps every hidden version for 7 days after its hide. A delete through Longhorn or the S3
  API writes hide markers, so the data stays recoverable for those 7 days. A delete that
  names each version removes every unlocked version at once.
- **A deleted B2 bucket.** B2 refuses to delete a bucket that holds any file, and a locked
  version cannot be deleted without `bypassGovernance`. A bucket that is gone therefore held
  no locked version, and nothing in B2 survives it.
- **R2 etcd snapshots.** `npx wrangler r2 bucket lock list <r2_bucket>` must show the one
  rule over `etcd-snapshots/`. R2 keeps no versions: it refuses a delete of a locked
  snapshot with a 409, so every snapshot younger than the rule is still listed as usual.
  daniel-box's own disk keeps a further 28 local snapshots (kit item 3), which no R2 delete
  reaches.
- **The R2 daily tier (`longhorn/` on R2).** It has no lock and R2 keeps no versions. A
  delete there loses the volumes in the daily tier (kit item 4) for good. Rebuild each
  one the way
  [the no-backup volumes](longhorn-disaster-recovery.md#what-is-and-isnt-in-the-backupstore)
  are rebuilt.

The B2 lock does not make every surviving backup restorable. A Longhorn backup uploads only
the blocks that changed, so the older base blocks that a recent backup still references
carry no lock. A backup whose base blocks were deleted fails its restore even though its
`.cfg` survived. ADR-0041's *Consequences* has the detail, and
[#9685](https://github.com/DanielH2018/server/issues/9685) tracks the gap.

1. To stop further deletes, revoke the key that did them before you restore anything. In the
    Backblaze console (kit item 5), delete the Longhorn application key; in the Cloudflare
    dashboard, revoke the R2 API token. If a console login did the delete, change that
    login's password and revoke its sessions first. Revoking the R2 token also stops the etcd
    snapshot upload until step 5 lands.
2. To stop Longhorn writing to or pruning the store while you work, disarm both targets with
    a PR that sets `k3s_longhorn_backup_armed: false` and `k3s_longhorn_r2_armed: false`. When
    that PR cannot reach the cluster, follow
    [Longhorn backups must stop and the disarm PR cannot reach the cluster](#scenario-longhorn-backups-must-stop-and-the-disarm-pr-cannot-reach-the-cluster).
3. To stop B2 expiring the hidden versions, delete the bucket's lifecycle rule in the
    Backblaze console, and note its value (`daysFromHidingToDeleting: 7`). Step 7 puts it
    back.
4. To read what survives in B2, list every version with the account's master key, which the
    B2 command-line tool v4 reads from `b2 account authorize`. A name whose newest version
    has the `action` `hide` is one that step 5 can bring back.

    ```bash
    b2 ls --versions --recursive --json b2://daniel-server-kopia/longhorn/ > versions.json
    jq -rs 'flatten | group_by(.fileName)[] | max_by(.uploadTimestamp)
      | select(.action == "hide") | .fileName' versions.json > hidden.txt
    wc -l hidden.txt
    ```

    To read what survives in R2, open the bucket in the Cloudflare dashboard (kit item 5)
    and browse the `etcd-snapshots/` prefix. Do not use the request in
    [Listing while k3s is stopped](k3s-etcd-restore.md#listing-while-k3s-is-stopped) yet.
    It reads `/etc/rancher/k3s/etcd-s3.env`, which holds the R2 key that step 1 revoked, so
    it fails with a 403 until step 6 lands. A 403 does not mean that R2 holds no snapshots.
    Fall back to daniel-box's local snapshots in
    `/var/lib/rancher/k3s/server/db/snapshots/` only when the dashboard lists none.
5. To make the hidden B2 versions current again, delete each hide marker with
    `b2 file unhide`. It takes one file per call, and each call spends one Class C
    transaction to find its marker, so check the daily caps in the Backblaze console and
    raise them for the day before you start. The loop skips `locks/`, so that no stale
    backup lock comes back.

    ```bash
    grep -v '/locks/' hidden.txt | while read -r name; do
      b2 file unhide "b2://daniel-server-kopia/$name"
    done
    ```

    Then re-run step 4. `hidden.txt` must hold only `locks/` names.
6. To give the cluster working credentials, mint a new B2 application key for the bucket
    without `bypassGovernance`, and a new R2 API token. Store each with
    [Rotating a value the cluster reads](../deploy/secret-rotation.md#rotating-a-value-the-cluster-reads)
    for `longhorn_b2_key_id`, `longhorn_b2_application_key`, `r2_access_key_id` and
    `r2_secret_access_key`. That procedure's step 3 covers
    `/etc/rancher/k3s/etcd-s3.env`, the host-package copy of the R2 key that an etcd restore
    reads. Re-arm both targets in the same PR, or in the next one.
7. To restore the lifecycle rule, add `daysFromHidingToDeleting: 7` back to the bucket in the
    Backblaze console once step 5 is done.
8. To restore what was lost, decide first whether anything was lost besides the backups.
    - **The live volumes are healthy.** Restore nothing. Take a backup of each volume from
        the Longhorn UI and check that it reaches `Completed`, so the store again holds a
        backup that does not depend on deleted blocks.
    - **Volumes are lost too.** Follow
        [Procedure (fresh host, total loss)](longhorn-disaster-recovery.md#procedure-fresh-host-total-loss)
        from its step 3. Force Backup → Sync in the Longhorn UI, because polling is off, then
        run its gates and restore. A restore that fails on a missing block is the gap the
        paragraph above this list describes: rebuild that volume instead.
    - **Cluster objects are lost too.** Restore etcd first with the
        [k3s etcd restore](k3s-etcd-restore.md#restoring), which needs kit item 2, the
        cluster token. A restore from a local snapshot passes `--etcd-s3=false`.

### Scenario: the laptop/machine holding your working access is dead, the lab hosts are fine

No part of normal operation runs on your own machine. daniel-box builds every host's package,
and `promote` and Flux apply the cluster. If your own working machine is what's gone, the lab
itself needs nothing done to it.

1. SSH into daniel-box directly using credentials from the password manager — it holds
   its own age key and its own checkout, so you can work from there without rebuilding
   anything.
2. If daniel-box itself is unreachable this way, clone the repo fresh (item 8, or straight
   from GitHub) onto any replacement machine, drop the recovery age key (item 1) at
   `~/.config/sops/age/keys.txt`, and confirm decrypt before doing anything else. Use the
   one-value decrypt in step 6 of *Annual drill*, because `sops -d secrets/secrets.yml` prints
   every secret. **Operator-only:** the agent guard denies any decrypt
   (`docs/claude/claude-shell-permissions.md`, *Inspecting a secret without decrypting it*).
3. From there, operate normally — `land.sh`, `probe.py`, etc., per the repo-root CLAUDE.md
   command tables. The cluster changes only through Flux's promotion: merge the change, and
   `land.sh` follows it. [Deploying by hand](../deploy/deploying.md) says which path applies a setup role
   or a Pi change.

### Scenario: the password vault is unreachable

Vaultwarden is a pod on daniel-box behind Traefik, so it is down in most of the outages this
page covers. Its data is the `vaultwarden-data` volume, which restores from R2 only after the
cluster and Longhorn are back. Until then, read the vault from a copy that does not need the
cluster. Every step is **operator-only**.

1. Read the kit values from their copy outside the vault first. The introduction to *The
   recovery kit* lists them, and none of them should need this scenario.
1. For any other entry, use a Bitwarden client that is already logged in to the vault: the
   desktop app, the mobile app or the browser extension. Each keeps an encrypted copy of the
   vault on the device. A client that is still unlocked shows that copy with no server, and
   its edits stay local until the server answers. Do not log a client out while the vault is
   down, because logging out deletes the copy.
1. A client that is locked asks for the master password, and it unlocks without the server. The
   operator tested this on 2026-12-23, in their words: "Bitwarden unlocks in airplane mode." The
   test covers the unlock only. Whether an entry opened was not reported.
1. If no client holds a usable copy, import the newest export from *The offline vault export*
   into any Bitwarden-compatible server: a fresh Vaultwarden, or a Bitwarden account. Use the
   server's import function, choose the Bitwarden JSON format, and give the export's file
   password. The export holds no attachments.

Once the cluster is back, restore `vaultwarden-data` by
[the Longhorn restore runbook](longhorn-disaster-recovery.md). An entry created or changed in a
temporary server during the outage is not in that restore, so copy it into the restored vault
by hand.

### Scenario: sudo refuses after a host's Ubuntu release upgrade

Ubuntu 26.04 selects sudo-rs as `/usr/bin/sudo`, and sudo-rs refuses some settings classic
sudo accepts. `/etc/sudoers.d/10-timestamp` carries none of them, and a test runs both
implementations' `visudo` on it. The release-upgrade procedure in
[Upgrading a host's Ubuntu release](../deploy/host-packages.md#upgrading-a-hosts-ubuntu-release) checks
this from a held root shell before the reboot. If a host already rebooted and sudo refuses, get
root at the host's console or in recovery mode, then run
`update-alternatives --set sudo /usr/bin/sudo.ws` to select classic sudo.

### Scenario: `systemctl restart k3s` never returns after an API-server flag change

`k3s_server_config` (`hosts/components/k3s-server/component.yml`) holds the server's flags,
`kube-apiserver-arg` among them. daniel-box's host package renders it into
`/etc/rancher/k3s/config.yaml.d/50-homelab.yaml`, and `homelab-k3s-restart` restarts k3s once
inside its window when it changes. An argument the API server does not recognise makes it
refuse to start, and the k3s unit is `Type=notify` with `TimeoutStartSec=0` — so the restart
**hangs indefinitely** instead of failing, which is the same symptom the `node-ip` note in the
component describes for a different cause. The restart unit cannot recover it, because its
gates read the API that daniel-box alone serves.

1. Read `tail -n 200 /var/log/k3s.log` on daniel-box. A rejected flag names itself. (Not
   `journalctl -u k3s`: k3s's own lines are priority info, which the journald cap drops;
   the package's unit drop-in sends them to that file instead.)
2. **Operator-only:** revert the PR on master. Once the builder publishes the reverted
   package, install it with `sudo apt-get install homelab-daniel-box=<previous version>`, then
   run `sudo systemctl daemon-reload` and `sudo systemctl restart k3s`. `dpkg` puts the previous
   `50-homelab.yaml` back, or removes it when the previous version shipped none.
3. Verify as `docs/recovery/upgrades/k3s-upgrade.md`'s *Verify the change, not just the workload* says, then
   `sudo rm /var/lib/homelab-k3s-restart/failed.sha256`, which the failed restart left behind.

A **wrong-but-valid** value is a different and much smaller problem. The `oidc-*` flags in
particular initialise asynchronously, so a misspelled or unreachable issuer leaves the API
server up and serving: OIDC logins fail and nothing else does. The root kubeconfig
authenticates by client certificate, which no `oidc-*` flag touches.

### Scenario: the author is unavailable and something is red

For a second person without deep familiarity with the repo:

1. Check the firing alerts first. Discord carries every page, and email carries the critical
   ones. `uv run python scripts/diagnostics/probe.py monitors` lists what is firing, and so does
   Karma at `karma.local.<domain>`, which needs an `admins` login and can silence an alert. Most
   alerts name a specific service or subsystem. If Karma is down, an operator with the root
   kubeconfig silences through the `amtool` binary in the Alertmanager image:
   `kubectl -n observability exec deploy/alertmanager -- amtool --alertmanager.url=http://localhost:9093 silence add alertname=<name> --duration=2h --comment=<why>`. `docs/reference/services.md` lists where each service
   runs, its route, its login and its backup tier. `k8s/roles/<name>/CLAUDE.md` says what it is.
2. If Alertmanager itself is unreachable (its own outage, or a cluster/WAN outage), check
   Healthchecks.io instead — it is off-site by design for exactly this case
   (`docs/monitoring/alerting/healthchecks-io-deadman.md`, *What is wired*). A silent check there means the
   underlying cron or the cluster itself stopped, not just the alert path.
3. Do **not** attempt an etcd restore, a Longhorn restore, or a SOPS key change without
   the author present, unless the situation is total loss of daniel-box and the runbooks
   above are the only path forward. Each of those procedures is destructive if run against
   the wrong target (`docs/recovery/k3s-etcd-restore.md`: "rolls the whole cluster back to the
   snapshot's moment").
4. If the fix is genuinely urgent and nobody with repo access is reachable, the recovery
   kit above (items 1, 2, 3, 7, 8) is what lets a competent operator rebuild from scratch —
   hand it to them rather than improvising a partial fix.

### Scenario: GitHub, GHCR or Sigstore is unreachable

**Operator-only to run.** The normal deploy path needs GitHub, GHCR and Sigstore at once:
`promote` runs on GitHub, the artifact lives on GHCR, and the OCIRepository verifies keyless
against the `promote` identity. While any of the three is down, no local path writes the
cluster, because no local script applies a k8s workload. This runbook publishes one artifact
to zot's local `homelab-manifests` repository, signs it with the break-glass key, and points
the OCIRepository at it. The kind drill `.github/workflows/flux-deletion-drill.yml` runs cases `break-glass` and
`break-glass-red` against the flux role's own break-glass templates. It does not run the
steps below on production.

1. Clone item 8's repo bundle and commit the change to apply on top of it.
1. Commit the break-glass source form: set `flux_break_glass: true` in
   `k8s/roles/flux/defaults/main.yml`. The OCIRepository `homelab` then names zot
   (`k8s/roles/flux/defaults/main.yml:flux_break_glass_url`), reads it anonymously over plain
   HTTP, and verifies against the Secret `flux-break-glass-key` instead of the keyless
   identity.
1. Check that the commit to render equals or descends from the commit that the cluster's
   OCIRepository status names in `org.opencontainers.image.revision`. Item 8's bundle is
   refreshed only with the age-key backup, so it can predate `prod`; `secrets/recovery_kit.yml`
   records the date of its last refresh. A render from an older
   tree prunes every tag added since and reverts every change since. If the bundle fails the
   check, render from a surviving host checkout that holds that commit.
1. Render with `homelab-render cluster` in placeholder mode, as the `render` job in
   `.github/workflows/promote.yml` does.
1. On daniel-box, put the kit's `cosign-linux-amd64` (item 8) on `PATH` as `cosign`, because no
   package installs it ([#13125](https://github.com/DanielH2018/server/issues/13125)). `flux` is
   already there, as `/usr/bin/flux`. Use the same shell for the next step, and go on only when
   `sha256sum` prints `OK`:

   ```bash
   cosign_dir="$(mktemp -d)"
   install -m 0700 <kit-dir>/cosign-linux-amd64 "$cosign_dir/cosign"
   echo "<COSIGN_SHA256 from .github/workflows/promote.yml>  $cosign_dir/cosign" | sha256sum -c --strict
   export PATH="$cosign_dir:$PATH"
   ```

1. On daniel-box, push the rendered bundle to zot's loopback port with the pinned `flux`
   CLI, then sign the digest it prints with the kit's private half. Sigstore is unreachable by
   assumption, so the signature skips the transparency log.

   zot lets anyone read but only its writer push, so the push and the signature both need
   the writer's credential. The user is `zot_k8s_writer_user` (`homelab-writer`), and the
   password is the SOPS key `zot_writer_password`. GitHub is down, so decrypt it from the
   `secrets/secrets.yml` in step 1's clone of the kit's bundle. On daniel-box the operator's
   user-home age key decrypts it, and on a rebuilt host the recovery age key (item 1) does
   (*The age keys*). The decrypt is **operator-only**: an agent never runs it. `cosign login`
   stores the credential in a throwaway `DOCKER_CONFIG`, which `flux push artifact` and
   `cosign sign` both read, so the password never appears on a command line:

   ```bash
   export DOCKER_CONFIG="$(mktemp -d)"
   sops -d --extract '["zot_writer_password"]' secrets/secrets.yml \
     | cosign login localhost:5006 -u homelab-writer --password-stdin
   digest="$(flux push artifact oci://localhost:5006/homelab-manifests:break-glass \
     --path=out --source=break-glass --revision="break-glass@sha1:$(git rev-parse HEAD)" \
     --insecure-registry --output=json | jq -r .digest)"
   cosign sign --key break-glass.key --tlog-upload=false --use-signing-config=false \
     --allow-http-registry --yes "localhost:5006/homelab-manifests@$digest"
   rm -rf "$DOCKER_CONFIG" && unset DOCKER_CONFIG
   ```

1. Apply the rendered OCIRepository `homelab` and the Secret `flux-break-glass-key` by hand.
   The bundle it serves carries the same source, so whichever Kustomization applies the
   OCIRepository keeps that source rather than reverting it.
1. Confirm `kubectl -n flux-system get ocirepository homelab` reads Ready with
   `SourceVerified=True`, and that every Kustomization reaches the new revision.

**What fires meanwhile.** `ProdMovedOutsidePromote` fires, because `prod`'s live digest no
longer matches `PROD_DIGEST`. That is expected. The break-glass path neither reads nor clears
`DEPLOY_HOLD`, which needs GitHub.

**A fresh or rebuilt cluster needs more steps first.** It holds neither zot nor the Flux
controllers. Run these after the render and before the push:

1. Import item 8's image archives on each node with
   `sudo k3s ctr -n k8s.io images import --all-platforms <archive>`. Leave out `--digests`: it
   adds an `import-<date>@<digest>` alias for the archive's whole `index.json`, and containerd
   2.x's CRI then fails every container create from that image ("failed to check if this is
   a checkpoint image"). Then check that `sudo k3s crictl inspecti <ref>` answers for each pinned
   reference.
1. Apply the rendered `cluster/cluster-base/` and `cluster/homelab-namespace/` directories, as
   `docs/deploy/flux-deploy-plane.md`'s *Bootstrapping Flux on a rebuilt cluster* applies them. Flux's
   pods and zot's pod name a homelab PriorityClass, and zot runs in the `homelab` Namespace.
1. Install the Flux controllers as step 3 of that section does, and wait for all three.
1. Bind zot's claim to a hostPath PersistentVolume. The claim names
   `longhorn-nobackup`, which no fresh cluster serves before Longhorn runs, and k3s here
   disables its bundled local-path provisioner. Write the PersistentVolume with:

   ```bash
   uv run python scripts/deploy_tools/fresh_cluster_drill.py volumes --out volumes/
   ```

   It writes one PV per claim that `deployment/zot` mounts (`zot-data`), pre-bound to it by
   `claimRef`. Each PV copies the claim's class, size and access modes, so the claim binds
   although no StorageClass serves it. The command prints a `sudo install -d` line per PV. Run
   each line on daniel-box, zot's node, before the apply. A hostPath volume
   ignores the pod's `fsGroup`, so the directory must already belong to the pod's user, and
   the PV's `type: Directory` refuses to mount a missing one. Then run
   `sudo k3s kubectl apply -f volumes/`. Plain `kubectl` on daniel-box is read-only, so each
   write in these steps goes through k3s's admin kubeconfig.
1. Create zot's writer Secret, then apply zot's render without its Secret. A placeholder
   render leaves the Secret's value a placeholder. Applying `cluster/zot/` as rendered would
   overwrite the real Secret, and zot's `zot-htpasswd` init container would hash the
   placeholder. The decrypt is the push step's, and as **operator-only**:

   ```bash
   sops -d --extract '["zot_writer_password"]' secrets/secrets.yml | tr -d '\n' \
     | sudo k3s kubectl -n homelab create secret generic zot-writer --from-file=password=/dev/stdin
   uv run python scripts/deploy_tools/fresh_cluster_drill.py zot --out zot/
   sudo k3s kubectl apply -k zot/
   ```

   Wait for `deployment/zot` in `homelab`. The `zot-tagger` CronJob's pods cannot pull their
   image, which the kit does not hold, until Docker Hub answers. The push does not need them.
   Once Flux applies the bundle, its own `zot-writer` Secret carries the same value from SOPS.

zot keeps its hostPath PV after Longhorn comes up, because a bound claim never moves. Once
Longhorn serves `longhorn-nobackup`, move the claim back to Longhorn. Nothing in it needs
keeping: a break-glass push sends the whole artifact again, and zot refills its cache from the
upstreams. While zot is at zero, each node's containerd falls back past it to the upstream
registries, so run these only while those answer:

1. Scale `deployment/zot` in `homelab` to zero.
1. Delete the `zot-data` claim and the `break-glass-zot-data` PV. The PV's reclaim policy is
   `Retain`, so the delete leaves the directory alone.
1. Let Flux reconcile zot. It recreates the claim on Longhorn and restores the rendered
   `replicas: 1`.
1. Remove `/var/lib/homelab-break-glass/` on daniel-box.

`flux-deletion-drill`'s case `fresh-cluster` is written to run these steps on a kind cluster
that resolves no name outside the cluster. Neither the node nor a pod resolves one, because
CoreDNS forwards to a dead port, so source-controller cannot reach ghcr.io or Sigstore by
name. A control on the node and one in a pod check this before the case is judged. The case
was added on 2026-11-08 (#7669), so read its `case=fresh-cluster` line in the latest run
before you rely on it. The case binds zot's claim with the same `volumes` command and no
StorageClass for `longhorn-nobackup`. It creates the `zot-writer` Secret from a throwaway
password, applies the same `zot` output, and pushes with that password in a `DOCKER_CONFIG`
written by `cosign login`. The case also follows the order in
`docs/deploy/flux-deploy-plane.md`, *Bootstrapping Flux on a rebuilt cluster*. It applies the
role's rendered `components.yaml`, then the source alone, then `cluster-vars` and a plumbing tag
that depends on it. `cluster-vars` fails to decrypt until the case creates `sops-age`. A stand-in
then restores a claim, and the root applied last must adopt that claim. It differs from a
rebuild in four ways. The case runs `ctr images import` and the volume's `install -d` in the node
over `docker exec`, so k3s's image import directory is not drilled. The case drops zot's node
pin, because no kind node is daniel-box. The runner pushes through a `kubectl port-forward`
instead of the node's loopback port. The case creates `sops-age` after the plumbing closure
rather than before the source.

**The way back to GHCR.** Re-pointing at GHCR first applies `prod`, which predates the
emergency change, and silently reverts it. So order the steps:

1. Push the break-glass commits to master with `flux_break_glass` back at `false`.
1. Wait until `promote` verifies a commit that contains them and moves `prod` there.
1. Apply `prod`'s OCIRepository by hand, as the flux role renders it with the lever off.
1. Confirm every Kustomization is Ready at `prod`'s origin revision and that
   `ProdMovedOutsidePromote` has cleared.

zot's NetworkPolicy admits source-controller on zot's port at all times, so neither
direction applies or deletes a policy by hand.
`k8s/roles/zot/builder.py:_network_policy` has the trade-off, in its `DECIDED:` marker for
that rule.

## Documented vs drilled

Never read a runbook's existence as proof it has been exercised. This table states only
what each source records — not what "should" have happened.

| Runbook | Drilled? | Evidence |
|---|---|---|
| k3s etcd restore (full, onto a replacement host) | **Partly, and ongoing.** The `--list-only` leg runs weekly by cron and has been verified since 2026-08-22. The full restore first passed 2026-09-11 — `offbox-daniel-box-1789094702.zip` restored in a throwaway guest on daniel-server and served 8 namespaces, 72 Deployments, 45 PVCs, 48 CRDs and 51 Secrets — and runs monthly since. A second guest joins the restored server as a k3s agent in the same monthly drill. Still not drilled: the restore onto a REPLACEMENT HOST, daniel-server rejoining under its own name, and the Longhorn reattach. | `docs/recovery/k3s-etcd-restore.md`, *The full drill runs monthly in a throwaway guest* |
| A dead daniel-box recovered from daniel-server's copies (*daniel-box is dead, daniel-server survives*) | **No.** The snapshot restore into a guest is the row above. Not drilled: daniel-server rejoining under its own name, Longhorn finding the replicas on its disk, and the salvage of a volume whose other replica is gone. | [#12780](https://github.com/DanielH2018/server/issues/12780), closed as not planned on 2026-12-22 |
| Longhorn volume restore | **Yes, and ongoing.** First attempt 2026-08-15 failed on a B2 cap (not the data); retry 2026-08-16 passed (`traefik-acme`, ~21s, verified real data). Scheduled nightly since 2026-08-19, rotating one volume per night over the full backup set since 2026-08-20. | `docs/recovery/longhorn-disaster-recovery.md`: "Assurance gap (known, narrowing)" |
| Restoring one claim, or one file, on a healthy cluster (*Restoring one claim on a healthy cluster*) | **Partly.** The restore of one backup into a throwaway volume is the nightly drill's, so the row above covers it. Not drilled: the Flux suspend, the swap of a live app's claim onto the restored volume, the resume, and the copy of a file back into a live claim. | `docs/recovery/longhorn-disaster-recovery.md`, *Restoring one claim on a healthy cluster* |
| SOPS decrypt with the recovery age key alone (no host key) | **Yes, once.** Passed 2026-11-20 on daniel-server, which holds no key for `secrets.yml`. The operator cloned the repo from GitHub, and the decrypt failed with no key loaded. With the recovery key in the shell's environment and no other key present, `sops` decrypted `longhorn_b2_endpoint`. A first attempt loaded the cluster key by mistake and failed, which is why item 1 says how to tell the two apart. Not drilled: the same decrypt from item 8's bundle instead of GitHub. | [#8522](https://github.com/DanielH2018/server/issues/8522); the steps are *Annual drill* below |
| SOPS onboarding (`age-keygen` → `sops updatekeys` → onboard) | **Yes, routinely** — the standard way every host (daniel-pi, whose key was removed on 2026-10-03, and daniel-box) was onboarded. Never specifically exercised as a *total-loss* recovery (starting from the recovery key rather than a host's own fresh key). | *Adding a host* in `docs/deploy/host-packages.md`; the `sops_setup` role created the key until H7.24b |
| Re-keying a rebuilt daniel-box (*Re-keying a rebuilt daniel-box*) | **No.** No daniel-box rebuild has run on the package path. | no doc claims otherwise |
| Reading the vault while it is down (*the password vault is unreachable*), and importing *The offline vault export* | **Partly, once.** On 2026-12-23 the operator unlocked a client offline: "Bitwarden unlocks in airplane mode." Not drilled: opening an entry offline, and the import of an export. | the operator's report of 2026-12-23 |
| daniel-pi rebuild from a blank SD card (*daniel-pi must be rebuilt from a blank SD card*) | **No, and waived.** The operator ruled on 2026-11-08 not to run the rebuild at the Pi's console ([#7505](https://github.com/DanielH2018/server/issues/7505)). CI's bootstrap cases run the script in a container against stub or simulated installs, so they cover neither the console steps nor the WireGuard restore. | `scripts/validate/validate_lib/bootstrap_repo_case.py` |
| Break-glass promotion (*GitHub, GHCR or Sigstore is unreachable*) | **Partly.** `flux-deletion-drill` verifies a bundle signed with a throwaway key through the flux role's break-glass source form on a kind cluster, and refuses one signed with another key. Its `fresh-cluster` case, added on 2026-11-08 (#7669), is written to run the fresh-cluster steps on a second kind cluster that resolves no name outside the cluster, on the node or in a pod: the controllers and zot run from image archives, and the zot role's render serves the bundle at `flux_break_glass_url`. Every case pushes to zot with a throwaway writer password and reads it anonymously, and the drill fails if zot takes a push with no credential. Read its `case=fresh-cluster` line in the latest run before you count it as drilled. Not drilled: the runbook on production, the `sops` decrypt of `zot_writer_password`, source-controller's fetch through zot's NetworkPolicy, k3s's image import directory, and the way back from the hostPath PV to Longhorn. | `.github/workflows/flux-deletion-drill.yml`, cases `break-glass`, `break-glass-red` and `fresh-cluster` |
| Rebuilding a cluster node on the package path (`docs/deploy/host-packages.md`) | **Partly, once.** The guest drill passed on 2026-11-12 (run `20261112T165424Z`): `bootstrap-host.sh` rebuilt daniel-box in a guest, and k3s, CoreDNS and `ufw` came up. Not drilled: the token, etcd and signing-key restores, daniel-server's join, and real hardware. | `docs/deploy/host-packages.md`, *The guest drill* |
| Planned shutdown of the whole lab (*a planned shutdown of the whole lab*) | **Partly, once.** The weekly reboot restarts both nodes together every week, which proves a simultaneous `shutdown -r` and the cold return after it, never a power-off. The UPS chain's `upsmon -c fsd` drill ran once, on 2026-11-08 (FSD at 12:58:23): both hosts powered off, and neither returned until #7628's firmware change, which no run has re-proved. | `hosts/components/host-maintenance/templates/homelab-reboot.j2`; `k8s/roles/nut/CLAUDE.md`; [#7415](https://github.com/DanielH2018/server/issues/7415) |
| daniel-pi waking the nodes after a power cut (*power returns after both nodes went down*) | **No.** Tests run the script against a fake clock, fake pings and a captured packet. No run has woken a node from a full power-off with it. | `hosts/components/pi-power-wake/CLAUDE.md`; [#12756](https://github.com/DanielH2018/server/issues/12756) |
| The return after a power cut, and the damaged-image fix (*power returns after both nodes went down*) | **Partly, once.** On 2026-12-15 the operator powered both servers off by hand, a planned shutdown that cut power hard, and daniel-box was down from 15:39 to 20:12 UTC. The operator deleted the four failing pods and ran `crictl rmi` for their images on daniel-box, and every replacement recovered. The replacements ran on daniel-server, so a fresh pull on the node that held the damaged image is untested. | [#12157](https://github.com/DanielH2018/server/issues/12157) |
| Recovery from a deleted or emptied backup store (*a backup store was deleted or emptied*) | **No.** ADR-0041 is Accepted, and its scratch-bucket step 1 passed on 2026-11-21 ([#9699 comment](https://github.com/DanielH2018/server/issues/9699#issuecomment-7065073692)). No run has un-hidden B2 versions or restored from them. | [ADR-0041](../adr/0041-b2-weekly-and-r2-etcd-snapshots-are-locked.md); [#9699](https://github.com/DanielH2018/server/issues/9699) |
| Full total-loss sequence end to end (etcd + Longhorn + redeploy, in order, on hardware with nothing pre-existing) | **No.** Each piece above has partial or full drill coverage on its own; the sequence has not been run together. | inferred from the above — no doc claims otherwise |

## Annual drill

Once a year, on a host that holds no key for `secrets/secrets.yml`. daniel-server qualifies:
it holds no user-home key, and its host key (item 11) decrypts only its own file. The drill
takes about 10 minutes. Every step is **operator-only**, because the guard denies an agent
any `sops` decrypt and an agent never handles a private key. Run every step as your own
user, never under `sudo`. The recovery key stays in one shell's memory and reaches no disk.

1. To confirm that the host and the shell hold no key, run both checks. The first must
    report no such file, and the second must print `0`. On macOS, also check
    `~/Library/Application Support/sops/age/keys.txt`.

    ```bash
    ls ~/.config/sops/age/keys.txt
    env | grep -c '^SOPS_AGE'
    ```

2. To get the encrypted file, clone the repo into a scratch directory, or restore item 8's
    bundle there. The repo is public, so the clone needs no credential.

    ```bash
    git clone --depth 1 https://github.com/DanielH2018/server.git /tmp/sops-drill
    cd /tmp/sops-drill
    ```

3. To prove that the host cannot decrypt on its own, run step 6's decrypt before you load
    the key. It must fail. If it prints a value, the host holds a key and the drill does not
    count.
4. To load the recovery key (item 1) into this shell only, run `read`, paste the
    `AGE-SECRET-KEY-1…` line and press Enter. `-s` keeps the key off the screen, and `read`
    keeps it out of the shell history.

    ```bash
    read -rs SOPS_AGE_KEY
    export SOPS_AGE_KEY
    ```

5. To check that the shell holds the recovery key and not the cluster key, print its public
    half. It must equal the first recipient of the generic rule in `secrets/.sops.yaml`.

    ```bash
    printenv SOPS_AGE_KEY | age-keygen -y
    ```

6. To decrypt one value that is not a credential, extract the B2 endpoint. The drill passes
    when `sops` prints a Backblaze hostname in the region that item 4 names.

    ```bash
    sops -d --extract '["longhorn_b2_endpoint"]' secrets/secrets.yml
    ```

7. To clean up, drop the key from the shell and delete the clone. Then close the terminal
    and clear the clipboard.

    ```bash
    unset SOPS_AGE_KEY
    cd ~ && rm -rf /tmp/sops-drill
    ```

8. Record the date, the host and the outcome in this doc's *Documented vs drilled* table,
    in the SOPS decrypt row.
