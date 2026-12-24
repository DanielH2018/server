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
reads a value as `{{ name }}`. A secret has a file of its own under `secrets/values/`. Flux
decrypts the ones the cluster reads with the cluster's age key (ADR 0022), and each host decrypts
the ones it reads with that host's key (ADR 0029).

- A direct Edit/Write to `secrets.yml` is **denied by the block-protected-edits hook** (content-based
  detection of the SOPS markers) — there's no way to "just quickly edit" it; use `sops` / `/add-secret`.
- `secrets/.sops.yaml` is tracked and holds public keys only. It lists the age recipients new and
  updated secrets are encrypted to. SOPS searches upward from its working directory, so run
  `sops` from `secrets/` or pass `--config secrets/.sops.yaml`.
- `.sops.yaml` gives a creation rule to a `.yml` or `.yaml` under `secrets/` only.
  **The vars files (`estate/vars.yml`, `k8s/vars.yml`, `hosts/vars.yml`, `hosts/<host>/vars.yml`) are
  NOT auto-encrypted and NOT hook-guarded** — a secret pasted into one would be committed in plaintext
  (gitleaks may catch it, but don't rely on that). Store a secret with `secret.py set` and reference
  it from a vars file, never inline it.
- Key names stay plaintext in the encrypted file, so `grep -c '^<name>:'` on it checks that a key
  exists, and `grep -c '^<name>: ENC\['` checks that its value is ciphertext. Both print a count,
  never a value.
