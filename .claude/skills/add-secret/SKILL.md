---
name: add-secret
description: Add a new SOPS-encrypted secret to secrets/secrets.yml and register it for rotation tracking. Use when the user wants to add a credential, token, or password that a template will reference.
allowed-tools: Bash, Read, Edit
disable-model-invocation: false
---

Add a new secret end-to-end, following the repo's documented flow (CLAUDE.md "Secrets
Management" + `docs/deploy/secret-rotation.md`). Run everything from the repo root (your worktree).

**Never print or echo a secret value.** It must not land in the transcript, the shell
history, or a log. When a value must be supplied by the user, hand them the command to run
themselves (via the `! ` prefix) rather than putting the value in a command you run.

## Inputs
- `name` — the secret variable name (snake_case; how templates will reference it as `{{ name }}`).
- The value, OR a request to generate one (e.g. a 32-byte token).

## Which stores the secret touches

What reads the secret decides which stores it touches. Each store has its own writer:

- **`secrets/secrets.yml`** holds every secret. You write it in step 3.
- **`secrets/cluster-vars.sops.env`** holds each value a cluster render substitutes.
  It holds every key any k8s builder or payload template references, not only the keys of Flux-owned
  services. Only the operator's `cluster_vars.py write` writes it (**operator-only**,
  because it decrypts).
- **A SOPS manifest under `secrets/cluster-manifests/`** holds the values of a Secret
  that Flux must not substitute. `write` writes it too.
- **A per-host SOPS file** holds the values its host reads. Its writer is the host-package
  plan's, not this skill's.
- **`flux-system/sops-age`** holds the cluster's private age key and no application value.
  Adding a secret never touches it.

So a secret that only a host reads (a Pi compose template, a host component) touches
`secrets.yml` here, and its host's file under `secrets/hosts/` through the host-package
writer. A secret that a k8s builder or payload template references also touches a cluster file,
which only the operator can write. Step 6 tells you which case you are in.

## Steps

1. **Check it doesn't already exist.** SOPS encrypts values but leaves key names in plaintext,
   so `grep -c '^<name>:' secrets/secrets.yml` answers without decrypting anything. `0`
   means the name is free. If it prints `1`, stop and tell the user. Never decrypt the file
   to inspect it; CLAUDE.md *Secrets Management* has why.

2. **Classify the tier** (this changes how you add it):
   - **pinned** (`authelia_storage_encryption_key` and similar break-glass
     keys): **DO NOT** `sops set` these — rotating/altering them is a DANGER procedure with
     data-loss risk. Stop and point the user at the `pinned` runbook in `docs/deploy/secret-rotation.md`.
   - **generated** — locally generated, no external coupling. Safe to generate. Register it
     `internal` when nothing accepts it from the internet without Authelia, and `assisted`
     otherwise or in doubt (`docs/deploy/secret-rotation.md`, *Tiers*).
   - **assisted / external** — value comes from a provider console or has an app-side step.

3. **Add the secret** (`secrets/.sops.yaml` gives a creation rule to `.yml`/`.yaml` files under
   `secrets/` only, so `secrets.yml` stays encrypted on disk; a vars file is never encrypted):
   - **Preferred (value stays private):** tell the user to run it themselves —
     `! sops secrets/secrets.yml` — add the `name: value` line in the editor, save, exit.
   - **A generated value:** generate and set without echoing the value:
     `openssl rand -base64 32 | jq -Rc . | sops set --value-stdin secrets/secrets.yml '["<name>"]'`
     (the value is never printed, and never reaches `sops`'s argv). `--value-stdin` parses
     stdin as JSON and refuses a bare string with `Value for --set is not valid JSON`, so
     `jq -Rc .` quotes it first. Neither settings file allow-lists these commands, so expect
     a permission prompt.
   - **A value the user pastes:** the user runs the command under *Storing a value from a
     prompt* in `docs/deploy/secret-rotation.md`, in their own terminal. Never put a value in a
     command: it stays in the shell's history file.

4. **Verify encryption** — `grep -c '^<name>: ENC\[' secrets/secrets.yml` must print `1`.
   That proves the key exists and its stored value is SOPS ciphertext, and it prints a count,
   never a value. Do not run `git diff` on the file: its `diff=sops` driver decrypts before
   diffing. The first deploy that reads the value proves it decrypts.

5. **Reference it in the role** (if a service uses it): a builder reads the key as `ctx["name"]`
   and writes it only as a bare f-string field (`docs/deploy/homelab-render.md`, *A role's builder*,
   *Secrets*). A payload template under the role's
   `templates/config/` uses `{{ name }}`. A Pi Docker service reads a
   secret through its package instead: add the key to `keys:` on the `compose.env` output in
   `hosts/components/pi-compose/component.yml`. Skip steps 3 and 4 for it: with the key in the
   tree, `uv run python scripts/secrets_mgmt/secret.py set <name>` prompts for the value and
   encrypts the secret's own file under `secrets/values/` for the Pi.

6. **Check whether the cluster reads it.** Run
   `uv run python scripts/secrets_mgmt/cluster_vars.py check`. It reads no plaintext and
   needs no key. If it fails naming `<name>`, for example `the cluster render references
   <name>, and the cluster file does not hold it`, the key is cluster-referenced. Then:
   - Finish steps 7 and 8, but **stop before opening the PR**. CI runs the same `check`
     and fails until the cluster file holds the key.
   - Hand the operator the next step: `uv run python scripts/secrets_mgmt/cluster_vars.py
     write` on this branch (**operator-only**), then a commit of the cluster files it
     rewrote. Never run `write` yourself, and never hand-edit a cluster file: a hand edit
     breaks its SOPS MAC.
   - Name the branch and the key in your report, so the operator can pick it up.

   If `check` prints `clean`, no cluster render references the key, and you may open the PR.
   If it fails naming only other keys, the tree was already stale: report that instead.

7. **Register for rotation tracking:** `uv run python scripts/secrets_mgmt/secret_rotation.py sync` — this
   reconciles `secrets/secret_rotation.yml` (plaintext registry: names/tiers/dates, no values)
   with the live secret names and assigns a tier and today's date. `sync` knows only
   `*_user`/`*_username` (`ignore`); every other name lands in `assisted`. **If step 2 classified
   the key `internal`, `external` or `pinned`, edit its `tier` in the registry now** — `sync`
   preserves the edit. Then
   `uv run python scripts/secrets_mgmt/secret_rotation.py audit` to confirm it registered cleanly.

8. **Commit** — stage the plaintext registry change, the (still-encrypted) secrets file, and
   any builder or template edit, then commit.

## Done when
- Step 4's `grep -c '^<name>: ENC\['` prints `1`, `secret_rotation.py audit`
  shows it registered (`scripts/secrets_mgmt/secret_rotation.py:cmd_audit`), and the change is committed. Report which builder or template now references it and
  which deploy tag would apply it.
- For a cluster-referenced key, step 6's handoff is in the report, and no PR is open yet.

## Onboarding a host that cannot decrypt yet

A new host never becomes a recipient of `secrets/secrets.yml`. Multi-recipient is **OR**:
any listed key decrypts the whole file, so adding a host there would grant it every secret.
`hosts/bootstrap-host.sh` creates the host's key at its step 3, and the host decrypts only its
own `secrets/hosts/<host>.sops.yaml`. Steps 2 to 4 of *Adding a host* in
`docs/deploy/host-packages.md` add its creation rule and write its file; adding a recipient is
**operator-only**.

A rebuilt daniel-box is the exception, because the operator's `sops` runs there. *Re-keying a
rebuilt daniel-box* in `docs/recovery/break-glass.md` lists every rule and file its fresh key
joins. *The age keys* in the same doc says which hosts hold which key.
