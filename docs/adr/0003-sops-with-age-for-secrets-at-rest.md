---
id: "0003"
title: Secrets Encrypted in Git
status: Accepted
date: 2026-08-01
governs: []
---

# Secrets Encrypted in Git

Secrets live in this repo, encrypted with SOPS to age keys. That holds. Each secret has a file of
its own, and the cluster and each host decrypt with their own keys.

## Status

Accepted on 2026-08-01.
[The Cluster Decrypts Its Own Secrets](0022-the-cluster-decrypts-its-own-file-with-its-own-key.md)
changed who decrypts, and
[Each Secret Has Its Own File](0053-each-secret-has-one-file-encrypted-to-its-readers.md) changed
how they are stored.

## Context

The homelab deploys from a git repository, and a deploy needs credentials: API tokens, database
passwords and the SSO signing material. Keeping them out of the repo means a second distribution
channel that has to be as available as the repo and as reproducible on a rebuilt host.

Keeping them in the repo means encrypting them, with a scheme where a machine can decrypt with no
person present.

## Decision

Secrets live in the repo, encrypted with SOPS to age recipients. Each secret is a file under
`secrets/values/`, and `secrets/.sops.yaml` lists the public key of each machine.
`scripts/secrets_mgmt/secret.py set` is the only writer.

Multi-recipient is OR: any listed key decrypts the file. A new host is therefore onboarded by adding
its public key.

`secrets/secret_rotation.yml` tracks rotation separately. It is a **plaintext** registry of names,
tiers and dates, never values, and a daily timer audits it.

## Consequences

**A host that cannot decrypt has no age key.** `hosts/bootstrap-host.sh` creates the key on a new
host. [The secret-rotation runbook](../deploy/secret-rotation.md#changing-the-keys-every-file-is-encrypted-to)
has the steps to add a key.

**A decrypting command puts plaintext in the terminal**, the scrollback and any agent transcript. A
value exposed that way needs rotating. An agent never decrypts a file under `secrets/`.

**A removed Secret key can stay live.** Flux removes a key it owns and no longer applies. A key that
another field manager holds stays. `.claude/rules/k8s-templates.md`, *Removing a key from a Secret*,
has the behaviour.

**A hook denies a direct edit to a secret's file**, because an editor that writes plaintext over an
encrypted file destroys it silently.

**The vars files are neither encrypted nor hook-guarded.** Never put a secret value in one.

**Keys with no references are not necessarily orphaned.** Five of eight apparently unused keys were
hand-typed dashboard logins. A grep produces candidates, not a deletion list.

## What changed since

- As decided, one file, `secrets/secrets.yml`, held every value and the deploy decrypted it.
  [Each Secret Has Its Own File](0053-each-secret-has-one-file-encrypted-to-its-readers.md) replaced
  the file, and
  [The Cluster Decrypts Its Own Secrets](0022-the-cluster-decrypts-its-own-file-with-its-own-key.md)
  records the separate keys.

## Governs

No single line. `governs:` is empty; the decision is expressed by `secrets/.sops.yaml`.
