---
id: "0021"
title: What the Host Package Builder Trusts
status: Accepted
date: 2026-10-14
governs:
  - "hosts/lib/host_package_builder.py#the anchor is a commit on origin/master's first-parent chain"
---

# What the Host Package Builder Trusts

The package builder trusts a commit on `origin/master` with green CI, and checks no signature.
Every host installs what it builds as root. The decision holds.

## Status

Accepted on 2026-10-14, when the operator answered "Master + green CI."

## Context

A builder on `daniel-box` renders each host's package from the repository, signs the apt repository
and publishes it. Every host's updater installs those packages as root. The commit the builder
accepts is therefore the root of trust for every host.

No check for an operator's signature can pass on a master commit: `land.sh` squash-merges through
GitHub's API, so GitHub commits and signs the merge with its own key.

Three options were weighed:

1. **(a) Master plus green CI, and nothing more.**
1. **(b) A signed landing tag** that `land.sh` pushes and the builder verifies.
1. **(c) A manual approval gate for the Pi only**, by not enabling its updater timer.

Option (b) narrows nothing. The signing key would live on `daniel-box`, and a merged change to the
builder's own package reaches that key whatever the builder checks. The tag protects only if no
account that runs `land.sh` can reach its key, which in practice means the operator signs every
landing.

Option (c) is the only one that narrows what a merged commit reaches, and only for the Pi. Every Pi
change would then wait on the operator.

## Decision

The builder builds a commit on `origin/master`'s first-parent chain that has a green CI verdict
(`hosts/lib/ci_verdict.py:ci_walk_candidates`). `homelab-checkout-sync` uses the same anchor. The
builder checks no commit signature and no landing tag. Every host takes its packages on that anchor,
`daniel-pi0` included.

## Consequences

- **A merged commit reaches root on every host unattended.** On the Pi it arrives within one updater
  run, and the Pi carries the WireGuard endpoint.
- **The protection is the merge gate itself:** the branch ruleset, CI, and who can merge. A
  compromised merge path reaches every host.
- **The builder adds no trust check** and writes no `reason="trust"` refusal.
- **The builder's refusal reasons are a closed set.** The `reason=` label of
  `homelab_builder_unbuilt_since_timestamp_seconds` is one of `ok`, `hold`, `ancestry`,
  `keyring`, `ci`, `no-green`, `token`, `build`, `tools` and `canary`. `token` is a
  missing token, or a 401 or 403 from the check-runs read, so a revoked token never reads
  as `no-green`. `build` is a render or `nfpm` run that failed at the chosen commit.
  `hosts/lib/tests/package_builder/test_host_package_builder_refusals.py` holds this list equal to the
  builder's `REASONS`.
- **Option (c) stays available.** Dropping the enable link for the Pi's `homelab-updater.timer`
  switches to it, and the operator then starts each run by hand.
- **Moving to (b) needs a signing key out of reach of every account that runs `land.sh`.** No such
  key existed on 2026-10-14. Without one, a tag check adds a step and protects nothing.

## Governs

Builder step 5 reads the anchor in `choose` in
`hosts/lib/host_package_builder.py`. The `# DECIDED:` marker there
opens "the anchor is a commit on origin/master's first-parent chain" and cites this record.
`governs:` names it by that text rather than by line, so an edit above it moves nothing.
