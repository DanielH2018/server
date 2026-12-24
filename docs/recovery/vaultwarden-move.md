# Moving a password vault into Vaultwarden

How to move a vault from another Bitwarden-compatible password manager into the lab's
Vaultwarden, and how to back out. `k8s/roles/vaultwarden/CLAUDE.md` covers the signup window
that creates the account. Every numbered step below is **operator-only**, as is every row under
*Rolling back* except the replica change, which is a pull request.

## Import once

**An import does not remove duplicates.** A second import of the same export doubles every entry.

1. Import into an empty vault, from a password-protected JSON export. An account-restricted
   export imports only into the account that made it.
2. To retry, purge the vault first, then import again.
3. If an entry changed in the old vault after the export, copy it by hand.
4. The export holds no attachments. Download each one and add it to its entry.

## Run both vaults side by side

Keep both until every check below has passed.

1. In each client, add the Vaultwarden account beside the old one. Choose "Self-hosted" and
   `https://vaultwarden.local.<domain>`.
2. Treat the old vault as read-only. Every new or changed login goes into Vaultwarden.
3. From off the LAN, reach the vault over WireGuard. Unlock a phone in airplane mode.
4. Run the restore check below.
5. Make the first export by [the offline vault export](break-glass.md#the-offline-vault-export).

## Check that a backup restores to a usable vault

The nightly restore drill checks the database file, not that you can log in. Run this once
before you drop the old vault.

1. Restore the newest backup into a throwaway volume by the first two steps of
   [Recovering one file](longhorn-disaster-recovery.md#recovering-one-file). Do not run
   *Replacing a claim's data*, which deletes the live claim.
2. Run a throwaway Vaultwarden on the `recover-file-<pvc>` claim and reach it with a
   port-forward. Give it no route, and none of the live pod's labels, so the live Service does
   not select it.
3. Log the `bw` CLI in to each server in turn (`bw config server <url>`, `bw login`,
   `bw logout`), and compare these counts. The output names no entry:

    ```bash
    bw list items | jq 'group_by(.type) | map({type: .[0].type, n: length})'
    bw list folders | jq length
    ```

4. Delete the throwaway pod, then the claim, PV and volume by the last step of *Recovering one
   file*.

## Drop the old vault

1. Confirm that each value listed under
   [the recovery kit](break-glass.md#the-recovery-kit-everything-needed-from-outside-the-cluster)
   has a copy that depends on neither the lab nor the old vault.
2. Before you reduce the old account, check which two-step login methods and attachments it
   keeps, and move its two-step login to a method that stays.
3. Delete the old account, if at all, only after one more restore check and one more export.
   Stop any billing first, because deleting an account may not.

## Rolling back

| When | Roll back by |
|---|---|
| No client uses Vaultwarden yet | Set `vaultwarden_k8s_replicas` to `0`. The old vault is untouched, and the ingress probe for Vaultwarden fails while no pod runs. |
| The old account still exists | Copy the entries created or changed in Vaultwarden into it by hand, then remove the self-hosted account from each client. |
| The old account is deleted | Import the newest export into an empty vault on any Bitwarden-compatible server. |
| An image upgrade breaks the database | Restore the volume from the backup taken before the upgrade, and pin the previous image. |
