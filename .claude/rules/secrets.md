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
never commit plaintext. This file is the home of the key list and of the enforcement detail these
paths carry. A template reads a value as `{{ name }}`. A secret has
a file of its own under `secrets/values/`. Flux decrypts the ones the cluster reads with the
cluster's age key (ADR 0022), and each host decrypts the ones it reads with that host's key
(ADR 0029).

- The block-protected-edits hook **denies a direct Edit or Write to a secret's file**, which it
  detects by the SOPS markers in it. Change a value with `secret.py set` (the `add-secret` skill).
- `secrets/.sops.yaml` is tracked and holds public keys only: one line per machine that can
  decrypt. `secret.py set` takes a secret's recipients from it. It has no creation rules, so
  `sops` encrypts nothing on its own and `secret.py set` is the only writer. A change to this file
  needs the operator's approval.
- **The vars files (`estate/vars.yml`, `k8s/vars.yml`, `hosts/vars.yml`, `hosts/<host>/vars.yml`) are
  NOT encrypted and NOT hook-guarded** — a secret pasted into one would be committed in plaintext
  (gitleaks may catch it, but don't rely on that). Store a secret with `secret.py set` and reference
  it from a vars file, never inline it.
- A secret exists when `secrets/values/` holds a file of its name, so `ls` answers that.
  `secret.py check` fails on a file that holds plaintext, and prints no value.
