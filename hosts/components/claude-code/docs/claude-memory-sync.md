# Copying Claude's Memory Files

`homelab-claude-memory-sync.timer` copies daniel-box's Claude memory store to daniel-server
every 15 minutes, so that a session on daniel-server reads the same memory. daniel-box is the
source, the copy overwrites, and daniel-server's store is read-only. daniel-box's host package
ships the timer from the `hosts/components/claude-code/` component, whose `CLAUDE.md` carries the
contract.

## How the copy works

The copy is one-way:

- `rsync -a --delete` makes daniel-server's store match daniel-box's, including `archive/`. Without
  `--delete`, daniel-server would keep every entry daniel-box retired.
- daniel-server's store is read-only. `--chmod=a-w` strips every write bit from what the copy
  leaves there, directories included, so a session's write fails at once with
  `EACCES: permission denied`. A lesson learned on daniel-server belongs in daniel-box's store, a
  `CLAUDE.md` rule or a `findings.py` issue.

The read-only target needs no second step. rsync, running as the files' owner, adds the owner's
write bit back to a directory only while it changes that directory. A target left writable, with a
stray file in it, is emptied of the file and locked by the next run. A session on a store with no
write bit starts and reads the index as usual.

The contract (scope, mode, authoritative sources, abort valve, evidence and next-run review) is the
*Autonomous-role contract (`claude-memory-sync` ...)* section of
`hosts/components/claude-code/CLAUDE.md`. The unit runs as `sys_user`, so ssh uses that user's key
and the far files keep their owner.

## Checking it

To confirm the two stores match, run this on daniel-box. It prints nothing when they match:

```bash
rsync -ani --delete --chmod=a-w \
  /home/ubuntu/.claude/projects/-home-ubuntu-server/memory/ \
  daniel-server:/home/ubuntu/.claude/projects/-home-ubuntu-server/memory/
```

Without `--chmod=a-w` the command lists every file, because the two stores differ in their
write bits by design.

To write to daniel-server's store by hand, which only a repair needs, run
`chmod -R u+w` on it first. The next run strips the write bits again.

The source and the target are one path, `claude_code_operator_memory_dir`. To read it as the
installed unit has it, run
`systemctl cat homelab-claude-memory-sync.service`; its `ExecStart` names source, then target.

To see what the last runs changed, run `journalctl -u homelab-claude-memory-sync -n 50`.

To turn the copy off, set `claude_code_memory_sync_enabled: false`; the contract's *Mode* line has the
mechanics. daniel-server keeps the store the last run wrote, still read-only. To let sessions
there write it again, run `chmod -R u+w` on the store once.

## Why it works this way

- **2026-10-01.** The operator chose daniel-box as the source. Nothing kept daniel-server's store
  in step, so fan-out sessions there loaded a stale index that contradicted the root `CLAUDE.md`.
- **2026-11-14.** The target became read-only. A write there used to succeed, and the next run
  replaced or deleted the file without a message
  ([One Check per Kind of Fact](../../../../docs/adr/0031-each-kind-of-fact-has-one-stateless-detector.md)).
