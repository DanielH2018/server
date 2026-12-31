# A Lost Phone or Computer

What to close when a personal device is lost or stolen, in order. The first section closes the
known ways that device can run a command on a server. Every step is **operator-only**. Work from
another device you trust, on the home network. No step here has been drilled.

If you are not sure what the device could reach, do every step. The cost is new sign-ins and some
setup on the devices you still have.

## Do these first

1. **Lock or erase the device** from its maker's page: Find Hub for Android, Find My for Apple,
   *Find my device* in the Microsoft account for Windows. An erase runs the next time the device
   is online, so carry on without waiting for it.
1. **Sign Claude out everywhere.** On claude.ai, open Settings → Account and choose the button
   that logs out of all devices. A signed-in Claude app can start a session on daniel-box, so
   this is a way to run commands from anywhere, with no VPN.
1. **Remove the device's SSH key** on each host it could sign in to. Do this for a phone with a
   terminal app too.
    - To see the keys, run `ssh-keygen -lf ~/.ssh/authorized_keys` on the host. The last words of
      each line name the device.
    - Delete that device's line from `~/.ssh/authorized_keys`, and leave the lines whose names
      end in `-machine`. The hosts use those to reach each other.
    - Removing the key does not end a connection that is already open. To see the open ones, run
      `w -h`. To end them all, run `sudo pkill -KILL -u ubuntu -x sshd-session` on each host. It ends
      your own connection too, so sign in again and run `w -h` once more.
1. **Sign every browser out of the homelab.** One that ticked *Remember me* stays signed in for a
   month, and code-server opens a terminal in the browser. To sign them all out, give
   `authelia_secret` and `authelia_oidc_hmac_secret` new values in one PR, as
   [Rotating a value the cluster reads](../deploy/secret-rotation.md#rotating-a-value-the-cluster-reads)
   describes. The first ends every browser session. The second ends claude.ai's access to the
   notes vault, so sign the vault connector in again afterwards. Tokens already issued last up to
   1 hour for the vault and 18 hours for Headlamp.
   If the password was saved on the device, change it too:
   [Authelia user passwords](../deploy/secret-rotation.md#authelia-user-passwords-mint-the-digest-then-store-both).
   If the device made your sign-in codes or held a passkey, remove that second factor in the
   portal's security settings and enrol another device.
1. **Remove the device from both VPNs.** Without a VPN it reaches no `.local` page from
   outside the home.
    - On the main VPN, open `wg-easy.local.<domain>` and delete the device's client.
    - On the Pi's backup VPN, follow
      [Remove a device](../edge/wireguard-private-homelab-access.md#remove-a-device). The command
      cuts the device off at once. Land the change the same day, because a restart of the VPN
      or of the Pi before then lets the device back in.

## Then close the sign-ins

1. **The password vault.** In the web vault, open Settings → My account and choose
   `Deauthorize sessions`. If the vault could have been open on the device, change the master password, then
   the passwords that matter most: email, GitHub, Cloudflare and the bank.
1. **Email, GitHub and Cloudflare.** Sign the device out on each account's security page. Whoever
   holds the email account can reset most of the others. On GitHub, also delete the device's SSH
   key and any token it held.
1. Sign the device out of every account that stores any part of the recovery kit.
1. **Notes sync.** The Obsidian plugin keeps its password on the device. Rotate
   `livesync_db_password` and `livesync_sync_token`, then enter both on every device you still
   have. The notes already on the lost device stay there until it is erased.
1. **Apps with a login of their own.**
    - Home Assistant: open your profile → Security and delete the device's refresh token.
    - Jellyfin: open Dashboard → Devices and delete the device.
    - Karakeep, freshrss and Navidrome: change the password or API key the app used.

## If it was a computer

A computer can hold more than sign-ins. Check these too.

- **A copy of this repo's decryption key,** `~/.config/sops/age/keys.txt`. No personal computer
  should hold one. If this one did, every secret in the repo is readable, so follow
  [Changing the keys every file is encrypted to](../deploy/secret-rotation.md#changing-the-keys-every-file-is-encrypted-to)
  and land that first, then rotate the secrets themselves.
- **The homelab token in its Claude settings.** Rotate `homelab_mcp_token`, then set the new value
  on the computers you still have.
- **Copies of the recovery kit.** If the computer held any part of it, replace that part as
  [The recovery kit](break-glass.md#the-recovery-kit-everything-needed-from-outside-the-cluster)
  describes.

## Check that it worked

- On daniel-box, daniel-server and daniel-pi5 (`ssh ubuntu@daniel-pi5.lan`), you recognise every line this
  prints. It counts the
  sign-ins in the current and rotated logs by account, address and key:

    ```bash
    sudo zgrep -ah 'Accepted ' /var/log/auth.log* | grep -Eo 'Accepted [a-z/-]+ for .*' | sed 's/ port [0-9]*//' | sort | uniq -c
    ```

    The hosts sign in to each other, so expect their addresses with large counts. To see when a
    line's sign-ins happened, run `sudo zgrep -ah '<address>' /var/log/auth.log*`. `journalctl`
    does not show them: sshd logs a sign-in at `info`, and the journal keeps `notice` and above.

- daniel-pi0 keeps no `auth.log`. Its audit log names the account and address of each session for
  about three days, so run this one the same day:

    ```bash
    sudo ausearch -i -m USER_START | grep -o 'acct=[^ ]* exe=[^ ]*sshd[^ ]* hostname=[^ ]* addr=[^ ]*' | sort | uniq -c
    ```

- `wg-easy.local.<domain>` shows no client for the lost device.
- Opening any homelab page on your other devices asks for a sign-in.
- The web vault's Settings → Security → Devices lists only devices you hold.

## If a check shows something you do not recognise

For a sign-in you do not recognise, or a Claude session you did not start, treat daniel-box as
read. A session there can copy this repo's decryption key, the GitHub sign-in and the machine key
to the other hosts, and the steps above do not take a copy back. From a device you trust:

1. **Change the keys every file is encrypted to first**, and land that change. A value stored before
   it is encrypted to the copied key, and the repo is public.
   [Replacing daniel-box's key](../deploy/secret-rotation.md#replacing-daniel-boxs-key) has the
   steps. It restarts about 60 services, so land it alone. Read *A suspected compromise needs more
   than this procedure* under
   [Rotating the cluster key](../deploy/secret-rotation.md#rotating-the-cluster-key) too.
1. **Then rotate the secrets themselves.** This is the step that counts, because a copy of the
   repo from before the key change still opens with the old key.
1. **Replace both machine keys**, as the machine keys entry under
   [`assisted` secrets](../deploy/secret-rotation.md#assisted-app-issued-regenerate-in-the-app-then-update-sops)
   describes. Delete any line you do not recognise from `~/.ssh/authorized_keys` on each host.
1. **Sign GitHub out on the servers.** In GitHub's account settings, revoke the access and the
   keys that daniel-box and daniel-server use, then sign in again on each.

After any restore from an older copy, repeat these removals. An older copy also restores
devices, sessions and passwords removed since. Start with the main VPN.

To let the replacement's SSH key in and set it up, start with
[the laptop scenario in Break glass](break-glass.md#scenario-the-laptopmachine-holding-your-working-access-is-dead-the-lab-hosts-are-fine).
