# Claude Shell Permissions — What Actually Decides

Full reference for how this repo's Bash and `kubectl` commands get auto-approved, prompted, or
denied. The repo-root `CLAUDE.md` carries the short always-on summary; this file holds the detail
behind it — the tables, the measured dates, and the caveats.

## Shell commands: who says yes, and who says no

Four things decide a Bash call. A refusal from either of the first two is final:

1. **claude-guard**, the dotfiles `claude_guard` package behind the user-level PreToolUse hook
   (`guard-pre-tool-use.sh`), refuses it, asks about it or stays silent.
   `claude_guard/core/rules.py` lists its rules, each with the calls it refuses and the calls it
   leaves alone.
2. **A settings deny rule** refuses it in every mode.
3. **A settings ask rule** prompts in every mode, auto mode included. A headless session passes
   `--permission-prompts none`, so there the call is refused.
4. **The permission mode** decides the rest. In auto mode that is the classifier, which reads the
   whole line. `autoMode.classifyAllShell` suspends every `Bash()` allow rule there. In any other
   mode, an allow rule or Claude Code's own list of read-only commands lets a call run, and
   everything else prompts.

**On daniel-box and daniel-server claude-guard approves nothing.** On a machine where the package's
older `deny.py` is the guard that decides, such as the Mac, it also approves commands that it can
prove only read. `claude-guard decider` prints which guard decides. The dotfiles
`claude-guard/README.md` describes both.

To ask claude-guard about a command, write it as a JSONL `{"command": "…", "cwd": "…"}` record and
run `claude-guard replay <file> --deny`. It prints each refusal and ask with its reason. Silence
means that the permission mode decides, not that the command is approved.

One command often replaces a loop around an `if`: `grep -L "limits:" …/*.j2` lists the files that
lack a pattern, and `grep -l` lists the files that have it.

### `kubectl` — what actually decides
**Read this before trusting the per-verb allow-list below: in a normal session that list decides
nothing.** Sessions default to auto mode (`defaultMode: auto`) with `autoMode.classifyAllShell: true`
in user settings, and that setting **suspends every `Bash()` allow rule while auto mode is active**.
So the classifier judges each `kubectl` command on its full text, and the verb tiers below only apply
in Manual mode or if `classifyAllShell` is turned off. Treat them as a fallback, not as the
mechanism.

**The cluster credential is the ceiling for `kubectl`, and it is lower than any of this.** Plain `kubectl`
authenticates as `system:serviceaccount:kube-system:homelab-readonly`, which holds `get list watch`
and nothing else (`k3s_readonly_sa_name` in `estate/vars.yml`). Every write
verb is refused by RBAC. `kubectl auth can-i` answers **no** for `delete pods`, `delete pvc` and
`pods/exec`, and `kubectl exec` returns *"cannot create resource pods/exec"* rather than a
permission prompt.

**`sudo k3s kubectl` is not an escape hatch — `sudo` is in `permissions.deny`**, so it is blocked
outright, not prompted. With the
read-only SA on one side and denied `sudo` on the other, **`promote` and Flux are the only write
path to this cluster.**

**That ceiling bounds `kubectl`, not the session.** A session holds everything its Unix user
holds. Remote Control sessions and new interactive sessions run as the `claude` user, which holds
neither the age key that decrypts the become password nor the repo owner's `gh` token
(`docs/claude/sessions/claude-agent-user.md`, *What the `claude` user cannot do*). A session that still runs as
`sys_user` holds both, and that user can read everything under its home. With the age key, such a session can decrypt every
secret in `secrets/values/`. With the token, it can merge its own PR through the
REST endpoint, which is how `land.sh` merges every landing.
The master CI gate's `pull_request` rule refuses a direct push to master from any token, so
every change reaches master as a PR. `promote` and Flux then apply master's k8s changes, and each host's `homelab-updater` installs
its host package as root. So
for a `sys_user` session the boundary is the permission layer this page describes, plus the PR
every change leaves. The unattended
Renovate session runs as its own user, on a token that can neither push nor merge
(`hosts/components/renovate-agent/CLAUDE.md`).

**A `Bash()` rule matches on `kubectl <verb>` and nothing finer — flags and sub-subcommands in the
rule are decorative.** The OTEL `tool_decision` stream shows:

- `Bash(kubectl get *)` matches `kubectl -n homelab get pods` — flag *position* is normalised away,
  so a rule is needed per verb, not per flag order. This part is convenient.
- `Bash(kubectl create job *)` also permitted `kubectl create namespace`, and
  `Bash(kubectl config view *)` also permitted `kubectl config get-clusters`. The trailing
  sub-subcommand does not narrow anything.
- A flag-level guard **cannot be written at all**: `Bash(kubectl apply --prune*)` failed to fire as
  an `ask` rule *and* as a `deny` rule, while `kubectl apply --prune …` ran unprompted.

So: only allow-list a verb whose **entire** surface is acceptable. Never write a rule that looks like
it narrows a verb — it doesn't, and it reads as a guarantee that isn't there.

**A pattern with an interior `*` does reach a flag.** Claude Code matches it against the whole
command, so user-level rules such as `Bash(find * -delete)` are not decorative: its denies of
`find` and `awk` commands were measured on 2026-09-26 (dotfiles #680). The rules in this repo's
`.claude/settings.json` are plain verb prefixes, so the limitation above applies to them.

**That limitation is exactly why `classifyAllShell` is on.** A `Bash()` rule cannot see a flag, so
`Bash(kubectl apply *)` also approves `apply --prune`; the classifier reads the whole line and can.
A 2026-08-08 decision blanket-allowed `exec`, `cp` and `port-forward` because no rule could
distinguish `exec -- cat …` from `exec -- rm -rf …`. That reasoning no longer binds. The classifier makes
that distinction, no allow rule names those verbs, and RBAC refuses `exec` regardless.

The tiers below describe the **Manual-mode fallback**, not what happens in a normal session:

- **Auto-approved, read-only:** `get`, `logs`, `describe`, `top`, `explain`, `events`,
  `api-resources`, `api-versions`, `version`, `diff`, `wait` and `auth` (this repo's
  `.claude/settings.json`), plus `config view` and `config current-context` (the chezmoi
  `settings.permissions.json`).
- **Prompted in Manual mode, classifier-judged in auto mode:** every mutating verb — `apply`,
  `create`, `patch`, `set`, `scale`, `label`, `annotate`, `cordon`, `uncordon`, `rollout`,
  `exec`, `cp`, `port-forward`. No allow list names them. The chezmoi
  `settings.permissions.json` records them as absent by intent rather than by omission, and RBAC refuses
  each write regardless, because plain `kubectl` authenticates as the read-only ServiceAccount.
- **`delete` is denied outright**, not prompted — `Bash(kubectl delete:*)` is in `permissions.deny`
  (user settings), which is evaluated before both the ask tier and the classifier and cannot be
  cleared by stating intent. RBAC already refuses it; the deny exists so a future credential
  widening cannot silently hand back `delete` against Longhorn PVCs and their B2 backup chain. Per-verb matching means the routine, safe `delete pod` (the Deployment recreates it)
  is denied too — accepted, because RBAC refuses that as well.
- **`drain` and `taint` are classifier-judged, not prompted** — they sit in `autoMode.soft_deny`, so
  the classifier blocks them unless you name the node and the operation. A soft block *clears on
  explicit user intent*, which is precisely why `delete` was moved up to a hard deny instead.
- **Never allow-listed, so the classifier judges them:** `replace` (`--force` = delete + recreate),
  `proxy` (a local API gateway authenticating as you), `debug` (`debug node/…` mounts the host
  filesystem in a privileged pod), `attach`, `run`, and `edit` (interactive — it just hangs for an
  agent).

`promote` and Flux apply every k8s change. Merge the change through `land.sh` rather than reaching
for a write verb.

## `git diff` on a SOPS path — why a pipe is denied and a flag is not

In this repo `git diff` on a secret's file prints ciphertext, because no `diff=sops` attribute
covers one. In a repo that sets the attribute, `git diff`, `git show` and `git log -p` decrypt
the file before printing it, and the plaintext lands in the terminal, the scrollback and any
agent transcript that captured the command. The guard is user-level and covers every repo.

That deny, `claude_guard.deny` behind `~/.claude/hooks/guard-pre-tool-use.sh`, denies
every `git diff`, `git show` and `git log -p` naming a SOPS path unless a content-free flag is
present. The rule is a flag rather than a filter because a filter that leaks everything when
mistyped is the wrong shape for the job. A `grep -E '^[-+][a-z_]+:'` pipe without `-o` prints the
whole matching line, key and plaintext value together. A flag that emits no content cannot leak
however it is typed.

## Inspecting a secret without decrypting it

`claude_guard.deny.sops_decrypt`, behind the same `~/.claude/hooks/guard-pre-tool-use.sh`,
denies every `sops` command that decrypts. It matches `-d` alone or inside a combined short
flag, `--decrypt`, and the `decrypt`, `exec-env` and `exec-file` subcommands. `sops -d
--extract '["one_key"]'` is denied too, because one value in the transcript is still a leak.
The guard matches the command text, so a here-document or a `python3 -c` whose body
contains such a command is denied as well. The guard is user-level (dotfiles), not in this
repo's `.claude/hooks/`.

What an agent can check without plaintext:

- **Whether a secret exists.** Its file under `secrets/values/` is named for it, so
  `ls secrets/values` answers that.
- **Whether its value is ciphertext.** `uv run python scripts/secrets_mgmt/secret.py check`
  prints `secret check: clean` when every file is ciphertext for exactly its readers.

Neither command prints a value. Whether a value *decrypts* is proven by the
deploy that reads it. A runbook step that decrypts on purpose, such as the break-glass
decrypt check, is marked operator-only where it appears.
