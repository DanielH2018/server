---
id: "0003"
title: Secrets are encrypted at rest with SOPS and age, in the repo
status: Accepted
date: 2026-08-01
governs: []
---

# ADR-0003: Secrets are encrypted at rest with SOPS and age, in the repo

## Status

Accepted.

2026-10-15: [ADR-0022](0022-the-cluster-decrypts-its-own-file-with-its-own-key.md) amends
this decision, and the operator accepted it the same day: the cluster decrypts its own cluster
file with its own age key, and never `secrets.yml`.

2026-10-23: the same record amends this decision a second time, and the operator accepted it
the same day: a host that runs from a package decrypts its own per-host file with its own key,
and never `secrets.yml`.

Amended by [ADR-0029](0029-each-host-is-configured-by-its-own-package-not-ansible.md) on
2026-11-12. The `community.sops.sops_decrypt` lookup that the decision names no longer exists,
because ansible-core and its collections are deleted. The two readers above replaced it, and
`secrets.yml` stays the encrypted source of record.

Amended by [ADR-0053](0053-each-secret-has-one-file-encrypted-to-its-readers.md) on 2026-12-24.
Each secret has a file of its own, so `secrets.yml` no longer exists and nothing in this repo sets
`diff=sops`. The rest of the decision stands.

## Context

The homelab is deployed from a git repository by Ansible, and the deploy needs credentials:
API tokens, database passwords, the SSO signing material. Keeping them out of the repo means
a second distribution channel that has to be as available as the repo and as reproducible on
a rebuilt host, which is a second system to get right.

Keeping them in the repo means encrypting them, and that requires a scheme where a host can
decrypt without a human present — the deploy runs from a timer.

## Decision

Secrets live in `secrets/secrets.yml`, encrypted with SOPS to age recipients.
`secrets/.sops.yaml` lists the recipients and auto-encrypts anything under a `vars/` or
`secrets/` directory. At deploy time the `community.sops.sops_decrypt` lookup decrypts values
in place.

Multi-recipient is OR: any listed key decrypts the whole file, which is what lets a new host
be onboarded by adding its public key rather than by re-keying anything.

Rotation is tracked separately in `secrets/secret_rotation.yml` — a **plaintext** registry of
names, tiers and dates, never values — with a daily cron pushing a monitor.

## Consequences

**A host that cannot decrypt has no age key**, so onboarding is its own
procedure: run `hosts/bootstrap-host.sh` on the new host to generate its key, add the public key to
`.sops.yaml`, `sops updatekeys` from a host that can already decrypt, commit, pull.

**`git diff secrets/secrets.yml` prints plaintext credentials.** `.gitattributes` sets
`diff=sops`, so git decrypts before diffing. The committed blob stays encrypted — this is a
review-hygiene trap, not a repo defect, and the driver is worth keeping because an encrypted
diff is unreadable. But the plaintext reaches the terminal, the scrollback and any agent
transcript that captured the command, so a value exposed that way needs rotating. A reviewer
did exactly this on 2026-08-24. To see which keys changed without their values, diff the
names.

**`kubectl apply` leaves stale Secret keys behind.** Removing a key from a manifest does not
remove it from the live Secret once ownership breaks.

2026-11-05: this consequence holds only for a Secret that `kubectl apply` writes. Flux applies
every entry in `k8s/services.yml`, so no deploy applies a Secret that way.
Flux's server-side apply removes a key it owns and
no longer applies. A key that another field manager holds still stays live.
`.claude/rules/k8s-templates.md`, *Removing a key from a Secret*, has the behaviour
under Flux.

**A direct edit to `secrets.yml` is denied by a hook**, because an editor that writes
plaintext over an encrypted file destroys it silently.

**`inventory/` is neither auto-encrypted nor hook-guarded.** A secret pasted into
`host_vars` or `group_vars` commits in plaintext, and nothing stops it.

**Keys with no references are not necessarily orphaned.** Five of eight apparently unused
keys turned out to be hand-typed dashboard logins. A grep produces candidates, not a
deletion list.

## Governs

No single line. `governs:` is empty; the decision is expressed by `secrets/.sops.yaml`.
