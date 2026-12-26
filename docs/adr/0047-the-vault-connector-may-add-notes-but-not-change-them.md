---
id: "0047"
title: Claude May Add Vault Notes
status: Accepted
date: 2026-12-04
governs: []
---

# Claude May Add Vault Notes

## Status

Accepted on 2026-12-04. The operator ruled that day to give Claude write access in two steps
([#10535](https://github.com/DanielH2018/server/issues/10535)). This record is step 1. It
supersedes in part [Claude Can Read the Obsidian Vault](0043-the-vault-is-exposed-through-an-oauth-remote-mcp-server.md),
whose *Decision* made the server read-only. Step 2, replacing a section and moving a note, is
[#11358](https://github.com/DanielH2018/server/issues/11358). The operator ruled for it on
2026-12-07, and
[Claude May Edit and Move Vault Notes](0049-the-vault-connector-may-replace-a-section-and-move-a-note.md) supersedes the
add-only rule below.

## Context

[Claude Can Read the Obsidian Vault](0043-the-vault-is-exposed-through-an-oauth-remote-mcp-server.md) exposed the Obsidian vault to Claude read-only and deferred writes to a second
decision. The `livesync-cli` daemon already syncs `/vault` both ways, so a file the server
writes there reaches CouchDB and every Obsidian device. Claude Duet asks for approval before
sending, paying or deleting, but its classifier does not necessarily treat a note edit as
sensitive. A write tool therefore has to be safe without that prompt.

A write that only adds text leaves a mistake visible and easy to remove: a stray note, or a
stray paragraph at the end of one. A write that overwrites text in place, or a move that
rewrites links across many notes, can destroy text in one call.

## Decision

The `vault-mcp` container mounts the vault claim read-write and serves two write tools,
`create_note` and `append_to_note`. `create_note` makes a note that did not exist and refuses
an existing one. `append_to_note` adds text to the end of an existing note and changes none of
its text. No tool overwrites, moves or deletes a note. Both writes go through
`k8s/roles/vault-mcp/files/vault_notes.py:Vault`, so a hidden path, an excluded folder and a
path outside the vault are refused as they are for a read. Each tool's description says what
it changes, and its MCP annotations mark it as a non-destructive write, so a client's approval
prompt can show it.

## Consequences

- **A device's LiveSync history is the undo.** The server keeps no copy of its own. A bad
  append is removed by editing the note on a device, or by restoring an earlier version on a
  device that has one.
  [Claude May Edit and Move Vault Notes](0049-the-vault-connector-may-replace-a-section-and-move-a-note.md) has which
  versions a device keeps.
- **Two edits at once leave a LiveSync conflict.** The daemon pushes the server's append as a
  new revision. A device that edited the same note at the same time produces a conflict that
  Obsidian shows, not a lost version. This holds only while the server appends in place and
  never writes a temporary file under `/vault`, which the daemon would push as a note.
- **A new name may not differ from an existing one only by case.** The claim is
  case-sensitive, but the Obsidian devices usually are not, so two such names would collide
  on a phone. `create_note` refuses them, and any character Obsidian refuses in a file name.
- **The way back to read-only is the mount and the two tools.** Restoring `readOnly: true`
  on the mount and removing both tools returns the server to the [Claude Can Read the Obsidian Vault](0043-the-vault-is-exposed-through-an-oauth-remote-mcp-server.md) record's state. No setting
  switches writes off.
- **Step 2 needs a third decision.** `replace_section` and `move_note` change existing text,
  so they stay out until the operator rules on
  [#11358](https://github.com/DanielH2018/server/issues/11358).

## Governs

- `k8s/roles/vault-mcp/files/vault_server.py`, the `# DECIDED: the write tools only add text`
  marker above the write tools.
