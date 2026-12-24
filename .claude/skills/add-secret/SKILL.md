---
name: add-secret
description: Add a new SOPS-encrypted secret in a file of its own under secrets/values/ and register it for rotation tracking. Use when the user wants to add a credential, token, or password that a template will reference.
allowed-tools: Bash, Read, Edit
disable-model-invocation: false
---

Add a new secret end-to-end. `docs/deploy/secret-rotation.md`, *A secret in its own file*, says
what the file holds and who can open it. Run everything from the repo root (your worktree).

**Never print or echo a secret value.** It must not land in the transcript, the shell
history, or a log. When the user supplies the value, hand them the command to run in their own
terminal rather than putting the value in a command you run.

## Inputs
- `name` — the secret variable name (snake_case; how templates will reference it as `{{ name }}`).
- The value, OR a request to generate one (e.g. a 32-byte token).

## Steps

1. **Check that the name is free.** `ls secrets/values` must list no file named for it. If one
   is there, stop and tell the user: `secret.py set` replaces the value of a secret that has a
   file.

2. **Classify the tier** (this changes how you add it):
   - **pinned** (`authelia_storage_encryption_key` and similar break-glass
     keys): **DO NOT** set these — altering them is a DANGER procedure with
     data-loss risk. Stop and point the user at the `pinned` runbook in `docs/deploy/secret-rotation.md`.
   - **generated** — locally generated, no external coupling. Safe to generate. Register it
     `internal` when nothing accepts it from the internet without Authelia, and `assisted`
     otherwise or in doubt (`docs/deploy/secret-rotation.md`, *Tiers*).
   - **assisted / external** — value comes from a provider console or has an app-side step.

3. **Reference it where it is read.** This comes before the value, because `secret.py set`
   encrypts the file to the readers the tree names.
   - A role's builder reads the key as `ctx["name"]` and writes it only as a bare f-string field
     (`docs/deploy/homelab-render.md`, *A role's builder*, *Secrets*). A payload template under
     the role's `templates/config/` uses `{{ name }}`.
   - A value the cluster reads that spans lines, or is digits only, ships in a Secret of its own
     that the role lists in `render_sops_manifests` (`docs/deploy/flux-deploy-plane.md`, *Secrets
     that ship whole*). `secret.py set` takes the file's format from that list.
   - A Pi Docker service reads it through its package: add the key to `keys:` on the
     `compose.env` output in `hosts/components/pi-compose/component.yml`.
   - A host component names it in `keys:` of an output, and a host package in `credentials:`.

4. **Set the value.** The command needs no private key, prints the readers and never the value,
   and refuses a value that a reader cannot carry.
   - **A generated value:** `openssl rand -hex 32 | uv run python scripts/secrets_mgmt/secret.py set <name>`.
   - **A value the user holds:** the user runs
     `cd <your worktree> && uv run python scripts/secrets_mgmt/secret.py set <name>` in their own
     terminal, and pastes the value at the hidden prompt.

5. **Check it.** `uv run python scripts/secrets_mgmt/secret.py check` must print
   `secret check: clean`: the file is ciphertext, for exactly its readers. Do not run `git diff`
   on the file, because its `diff=sops` driver decrypts before diffing.

6. **Register for rotation tracking:** `uv run python scripts/secrets_mgmt/secret_rotation.py sync` — this
   reconciles `secrets/secret_rotation.yml` (plaintext registry: names/tiers/dates, no values)
   with the live secret names and assigns a tier and today's date. `sync` knows only
   `*_user`/`*_username` (`ignore`); every other name lands in `assisted`. **If step 2 classified
   the key `internal`, `external` or `pinned`, edit its `tier` in the registry now** — `sync`
   preserves the edit. Then
   `uv run python scripts/secrets_mgmt/secret_rotation.py audit` to confirm it registered cleanly.

7. **Commit** the secret's file, the registry and the edits of step 3 together, and open the PR.

## Done when

`secret.py check` is clean, `secret_rotation.py audit` shows the secret registered
(`scripts/secrets_mgmt/secret_rotation.py:cmd_audit`), and the change is committed. Report which
builder or template references it and which deploy tag applies it.

## Onboarding a host that cannot decrypt yet

A host decrypts only the secrets its own tree names, with the key that
`hosts/bootstrap-host.sh` creates at its step 3. *Adding a host* in
`docs/deploy/host-packages.md` has the steps. Adding a recipient is **operator-only**.

A rebuilt daniel-box needs more, because the operator's `sops` runs there. *Re-keying a
rebuilt daniel-box* in `docs/recovery/break-glass.md` lists every rule and file its fresh key
joins. *The age keys* in the same doc says which hosts hold which key.
