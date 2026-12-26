---
id: "0053"
title: Each Secret Has Its Own File
status: Accepted
date: 2026-12-24
governs: []
---

# Each Secret Has Its Own File

## Status

Accepted. The operator chose it on 2026-12-22, and on 2026-12-24 asked for every secret to move.
It supersedes the storage half of
[The Cluster Decrypts Its Own Secrets](0022-the-cluster-decrypts-its-own-file-with-its-own-key.md) and amends
[Secrets Encrypted in Git](0003-sops-with-age-for-secrets-at-rest.md).

Two decisions of those records stand. A secret lives in the repo, encrypted with SOPS to age
keys. The cluster and each host decrypt with a key of their own.

## Context

One file, `secrets/secrets.yml`, held every value. [The Cluster Decrypts Its Own Secrets](0022-the-cluster-decrypts-its-own-file-with-its-own-key.md) kept it from the cluster and the
hosts, so each of them got a second file with copies of the values it reads. That made up to five
encrypted copies of one value.

- **A rotation had a step for each copy.** Two operator tools decrypted the source and wrote the
  copies. Until they ran, a reader kept the old value.
- **Finding a stale copy took code of its own.** CI holds no key, so it compared ciphertext
  digests, commit dates and recipients. The landing did the same again to name what a merge left
  stale.
- **Two open PRs that each added a secret always conflicted.** SOPS keeps one checksum over a
  whole file, so git cannot merge two edits of it.

## Decision

A secret has one file, `secrets/values/<name>.sops.env`, or `<name>.sops.bin` for a value a
substitution cannot carry. The file is encrypted to the machines that read it, to daniel-box and to
the off-site recovery key. No copy of a value exists in the repo.

`secrets/.sops.yaml` lists the public key of each machine once, and nothing else. `secret.py set`
works out the readers from the tree and writes the file. `secret.py check` runs in CI without a
key and fails when a file's recipients are not exactly its readers. The cluster's bundle and each
host's package carry the files their own tree names.
[How a secret is stored](../deploy/secret-rotation.md#how-a-secret-is-stored) has the detail.

## Consequences

**Storing a value needs no private key.** `set` only encrypts, so an agent can store a value it
generated. Reading a value back still needs a key, and an agent never does that.

**A secret that gains a reader needs its value again.** The tool cannot decrypt the file to
re-encrypt it, so the operator sets the value again or adds the key with `sops rotate`.

**One check got weaker.** The old writer held every value at once, so it also refused two values
that break a config field only together. `set` holds one value and cannot see that.

**A new recipient key restarts what reads the secret.** The restart digest is taken from the
ciphertext, which changes with the recipients (`scripts/lib/secret_store.py:digests`).

**The names of the secrets are file names.** They were already in plain text as keys of the old
file, so nothing new is public.

## Governs

No single line. `governs:` is empty; the decision is expressed by `scripts/lib/secret_store.py` and
`scripts/secrets_mgmt/secret.py`.
