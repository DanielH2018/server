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

The root `CLAUDE.md`, *Secrets Management*, is the home of the safety rules: never decrypt, and
never commit plaintext. This file is the home of the `.sops.yaml` and name-check mechanics, and of
the enforcement detail these paths carry. A template reads a value as `{{ name }}`. A secret has
a file of its own under `secrets/values/`. Flux decrypts the ones the cluster reads with the
cluster's age key (ADR 0022), and each host decrypts the ones it reads with that host's key
(ADR 0029).

- The block-protected-edits hook **denies a direct Edit or Write to a secret's file**, which it
  detects by the SOPS markers in it. Change a value with `secret.py set` (the `add-secret` skill).
- `secrets/.sops.yaml` is tracked and holds public keys only. It lists the age recipients new and
  updated secrets are encrypted to. SOPS searches upward from its working directory, so run
  `sops` from `secrets/` or pass `--config secrets/.sops.yaml`.
- `.sops.yaml` gives a creation rule to a `.yml` or `.yaml` under `secrets/` only.
  **The vars files (`estate/vars.yml`, `k8s/vars.yml`, `hosts/vars.yml`, `hosts/<host>/vars.yml`) are
  NOT auto-encrypted and NOT hook-guarded** — a secret pasted into one would be committed in plaintext
  (gitleaks may catch it, but don't rely on that). Store a secret with `secret.py set` and reference
  it from a vars file, never inline it.
- A secret exists when `secrets/values/` holds a file of its name, so `ls` answers that.
  `secret.py check` fails on a file that holds plaintext, and prints no value.
