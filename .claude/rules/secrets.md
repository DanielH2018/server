---
paths:
  - "secrets/**"
  - "estate/**"
  - "k8s/vars.yml"
  - "hosts/vars.yml"
  - "hosts/*/vars.yml"
  - "secrets/.sops.yaml"
---

# Secrets Rules

The root `CLAUDE.md`, *Secrets Management*, is the home of the safety rules: what `git diff` of
`secrets.yml` prints, never decrypt, and never commit plaintext. This file is the home of the
`.sops.yaml` and key-check mechanics, and of the enforcement detail these paths carry. A template
reads a value as `{{ name }}`. Flux decrypts the cluster's SOPS file with the cluster's age key
(ADR 0022), and each host decrypts its own file under `secrets/hosts/` with that host's key
(ADR 0029).

- A direct Edit/Write to `secrets.yml` is **denied by the block-protected-edits hook** (content-based
  detection of the SOPS markers) — there's no way to "just quickly edit" it; use `sops` / `/add-secret`.
- `secrets/.sops.yaml` is tracked and holds public keys only. It lists the age recipients new and
  updated secrets are encrypted to. SOPS searches upward from its working directory, so run
  `sops` from `secrets/` or pass `--config secrets/.sops.yaml`.
- `.sops.yaml` gives a creation rule to a `.yml` or `.yaml` under `secrets/` only.
  **The vars files (`estate/vars.yml`, `k8s/vars.yml`, `hosts/vars.yml`, `hosts/<host>/vars.yml`) are
  NOT auto-encrypted and NOT hook-guarded** — a secret pasted into one would be committed in plaintext
  (gitleaks may catch it, but don't rely on that). Keep secrets in `secrets/secrets.yml` and reference
  them from a vars file, never inline them.
- **Two open PRs that add a secret always conflict.** SOPS keeps one MAC over the whole of
  `secrets/secrets.yml`, and `cluster_vars.py write` rewrites the cluster-vars files, so git
  cannot merge two such edits even when their keys differ. Land a PR that adds a secret soon
  after the operator's `sops` step.
- Key names stay plaintext in the encrypted file, so `grep -c '^<name>:'` on it checks that a key
  exists, and `grep -c '^<name>: ENC\['` checks that its value is ciphertext. Both print a count,
  never a value.
