---
id: "0049"
title: Claude May Edit and Move Vault Notes
status: Accepted
date: 2026-12-07
governs:
  - "k8s/roles/vault-mcp/files/vault_server.py#DECIDED: a write may add text, replace one section or move a note"
---

# Claude May Edit and Move Vault Notes

## Status

Accepted on 2026-12-07. The operator ruled that day to build step 2 of the vault connector's
write access as
[#11358](https://github.com/DanielH2018/server/issues/11358) filed it. This record supersedes
in part
[Claude May Add Vault Notes](0047-the-vault-connector-may-add-notes-but-not-change-them.md), whose *Decision*
allowed only writes that add text.

## Context

[Claude May Add Vault Notes](0047-the-vault-connector-may-add-notes-but-not-change-them.md) gave Claude two writes that only add text, `create_note` and `append_to_note`, and
held the writes that change existing text for a third decision. The open question was whether
Duet's approval prompt fires on such a write. On step 1, Duet asked the operator before
calling `create_note`, so the prompt fires for an additive write. Whether it fires for an
overwrite or a move was not known before these tools existed.

An overwrite can destroy text in one call, and a move can edit many notes in one call. The
`livesync-cli` daemon pushes every one of those edits to CouchDB and every Obsidian device.

## Decision

The `vault-mcp` server adds two tools that change existing text. `replace_section` replaces the
text under one heading of a note, up to the next heading of the same or a higher level. It
refuses a heading that matches no section or more than one, and it returns the replaced text.
`move_note` moves or renames a note under the same destination checks as `create_note`. It then
rewrites each body link the move breaks, in any visible note, so the link resolves to the same
note as before. Both go through `k8s/roles/vault-mcp/files/vault_notes.py:Vault`, so a hidden,
excluded or out-of-vault path is refused as it is for a read. Both carry MCP's
`destructiveHint`, so a client's approval prompt can tell them from the additive writes. No
tool deletes a note or overwrites a whole one.

## Consequences

- **An undo is in the tool's result or in a device's LiveSync history.** `replace_section`
  returns the text it replaced, so Claude can put it back with a second call. A move is undone
  by moving the note back, which rewrites the links again. For any other edit, LiveSync's
  "Show history" command restores an earlier version that the device holds.
- **A device's history holds only the versions that device downloaded.** LiveSync does not
  fetch an older version from the server, and edits made while a device is closed arrive as one
  step. A device that had the note before Claude's edits can therefore undo them all, but not
  always one by one. A device that first downloads the note after them cannot undo them. This
  was tested on one computer on 2026-12-26: after two edits made while it was closed, its
  history held the second edit and the version from before both, but not the first edit. No
  phone was tested.
- **A move leaves some links as written.** Links in frontmatter, in code fences and in hidden
  or excluded notes are not rewritten, because the server reads only visible bodies. Obsidian
  shows such a link as unresolved.
- **The writes edit files in place.** Each rewrites the file and truncates it, never through a
  temporary file under `/vault`, which the daemon would push as a note. A move renames the file,
  which LiveSync syncs as a delete of the old path and a new note at the new one.
- **The approval prompt is checked live.** The operator confirms that Duet asks before a call to
  `replace_section` and to `move_note`, as it did for `create_note`. If it does not, that
  finding reopens this decision.
- **The way back is to remove the two tools.** Removing `replace_section` and `move_note`
  returns the server to the [Claude May Add Vault Notes](0047-the-vault-connector-may-add-notes-but-not-change-them.md) record's state. No setting switches them off.

## Governs

- `k8s/roles/vault-mcp/files/vault_server.py`, the
  `# DECIDED: a write may add text, replace one section or move a note` marker above the write
  tools.
