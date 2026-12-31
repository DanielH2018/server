# Obsidian Sync

Your notes sync between your devices through LiveSync, a database in the homelab
(<span class="fqdn" data-host="livesync">livesync.&lt;domain&gt;</span>). Every device holds the whole
vault, so no note is lost while sync is down. A change you made meanwhile syncs when the connection is
back.

## Obsidian is not syncing

First open Obsidian on that device, keep it on the screen and wait a minute. A phone stops the sync
when the app is in the background. When it still does not sync, read the error of the *Self-hosted
LiveSync* plugin:

| Error | Cause | What to do |
|---|---|---|
| 404 | The `X-Sync-Token` header is missing or wrong | Set the custom header in the plugin's remote settings to the value of `livesync_sync_token` |
| 401 | The password is wrong | Set the password in the same settings to the value of `livesync_db_password` |
| No answer | The network, or the `livesync` pod | Check that another service opens. Then see [a web page does not answer](../monitoring/alerting/alert-runbooks.md#ingressprobefailedcritical) |

[Secret Rotation](../deploy/secret-rotation.md#daily-use) says how to read or change the two values.
After a change, enter the new value on every device.

## One device is far behind

Let that device sync to the end before you edit on it. If it does not catch up, copy its vault folder
first, then use the plugin's option to rebuild the local database from the server.

## Claude reads a copy

The Obsidian connector for Claude reads a decrypted copy in the cluster, which follows the same
database. A note you change on a device reaches it only after that device has synced.
