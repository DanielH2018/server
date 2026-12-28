---
id: "0048"
title: zot Serves Container Images
status: Accepted
date: 2026-12-04
governs:
  - "k8s/roles/zot/defaults/main.yml#zot's count-based retention plus `keep-` tags from the tagger"
---

# zot Serves Container Images

One zot registry stores the images the cluster builds and caches the ones it pulls from ghcr.io,
lscr.io and docker.io. It replaced three `registry:3` processes and their weekly cleanup. This is in
force today. `k8s/roles/zot/CLAUDE.md` holds the rules for editing the role.

## Status

Accepted on 2026-12-04.

## Context

Three `registry:3` processes served the cluster's images: the push store `deploy/registry`,
`deploy/ghcr-mirror` for ghcr.io and lscr.io, and `deploy/dockerhub-mirror` for docker.io. Every
node's `registries.yaml` named the two mirrors, so a node kept a LAN copy of what it pulled and
could cold-start during a WAN outage.

distribution's proxy mode cannot expire what it caches safely. It counts a TTL from the fetch, so
any TTL deletes an image a pod still runs. Both mirrors therefore ran a zero TTL, and the
`registry-gc` host component pruned them offline once a week. It scaled each mirror to zero, pruned
the store against a keep set read from the cluster, garbage-collected, and warmed the mirror again.
That took about 3,900 lines: the script and its tests, the `ghcr-resume` sidecar that resumes a cut
GHCR blob, stamp files, a restore path and the `*ScaledToZero` alerts. It also left a weekly window
with each mirror down in turn.

A trial ran zot v2.1.23 beside the old registries with no node using it.

- **Pulls:** ghcr.io, lscr.io and docker.io all passed, with digests preserved under `http.compat:
  docker2s2`.
- **Faults:** all seven cases of the cut and token fault test passed, given enough sync retries.
- **Break-glass:** a `flux push artifact` to a local repository on the same zot, a cosign-layout
  signature, and a `flux pull` all passed.

zot's count-only retention failed the keep set three ways:

- It deleted every digest-pinned revision.
- It deleted a named tag outside its count.
- It deleted the platform manifest under a tag it kept.

A tag rule matching `^keep-`, placed ahead of the count rule, fixed the first and third. zot files
each tag under the first rule whose pattern matches it, so a `keep-` tag takes no count slot.

## Decision

zot replaces all three `registry:3` processes and `registry-gc`. It serves each upstream under its
own prefix (`ghcr/`, `lscr/`, `dockerhub/`), because it ignores containerd's `ns=` parameter. Each
node's `registries.yaml` reaches those prefixes through a k3s `rewrite`. Retention is count-based,
with `deleteUntagged`: one count, `zot_k8s_keep_versions`, bounds both the tag names and the
untagged manifests of every repository. The operator set it to 4 on 2026-12-23. A `zot-tagger`
CronJob tags every live digest and its node-platform child `keep-<digest>`, and removes the tags no
workload names any more. It replaces `registry-gc`'s keep set and its warm phase, because tagging a
digest zot lacks syncs it first.

## Consequences

- **The count decides how much the store grows, and the running images do not count.** On 2026-12-23
  the store held 38.2 GB of the claim's 84 GB, and the images the cluster ran came to 12.4 GB of it.
  The rest was old versions, nearly all of them untagged. A pull by digest is stored untagged, and
  the published bundle pins every image by digest. A multi-arch version is two untagged manifests,
  its index and one child, so a count of 4 keeps four old versions of an image this repo builds and
  two of a multi-arch one.
- **Neither a running version nor a version last-good names is deleted.** The tagger holds each
  running image, and its node-platform child, under a `keep-` tag. It deletes no `keep-` tag until
  every Kustomization has applied the digest the `last-good` tag names
  (`k8s/roles/zot/files/zot_tagger.py:on_last_good`). A promotion in progress, or one that failed,
  therefore keeps the `keep-` tags of the release a reset returns to. A Kustomization that stays
  suspended or unready stops the sweep, so old versions add up until it recovers. A role's
  `flux_suspend` gets no exemption, because the change that suspends a role can land with an image
  bump the role never applies. last-good then names an image no workload runs.
- **A newly pinned digest is safe before the tagger reaches it, however many untagged revisions land
  first.** A new digest has no `keep-` tag until the tagger's next run. A burst of pulls in one
  repository, such as two multi-arch rollouts between two runs, can push it outside the newest
  `zot_k8s_keep_versions`. zot removes an untagged manifest outside that count only once it is older
  than `retention.delay`, which `zot_k8s_retention_delay` sets to 24h. The age counts from when that
  repository stored the manifest.
    - The tagger reaches a new pin within one schedule period plus the Job's deadline, which is
      under an hour. A pin deferred by `zot_k8s_tagger_new_per_run` waits one run per three new
      digests of its upstream, so 24h covers a burst of about 430 new digests in one upstream.
    - `k8s/roles/zot/tests/test_zot_config.py::test_a_new_pin_outlives_its_wait_for_a_keep_tag_when_every_image_changes_at_once`
      holds the delay above the wait of the last pin in a burst in which every rendered image
      changes at once.
    - Tests of zot v2.1.23 confirmed the count and the delay, with pushed manifests on 2026-12-10
      and with pulled-through ones on the live zot on 2026-12-17 and 2026-12-18.
    - The count holds only while zot has a metaDB, which comes from zot's defaults. Without one, zot
      logs `keepUntagged policy requires metadata database` and removes every untagged manifest
      older than the delay. That was read from source, not measured. After a zot bump or a
      storage-config edit, check the log for the warning.
    - To check a removal, read the log and never GET the digest: a GET of a digest zot lacks syncs
      it back.
- **A rollback to a long-untagged digest is exposed until the next tagger run.** A digest the
  repository stored more than `retention.delay` ago and that no `keep-` tag holds any more is
  removable as soon as it falls outside the newest `zot_k8s_keep_versions`. last-good's digests keep
  their `keep-` tags, so this covers only a rollback past last-good. When a workload pins it again,
  the next GC pass, which runs every `zot_k8s_gc_interval` (12h), can remove it before the tagger
  tags it. That window lasts until the next run that tags it: up to one schedule period plus that
  run, longer when `zot_k8s_tagger_new_per_run` defers it, because the tagger budgets a digest with
  no `keep-` tag like a new one. The tagger's GET then syncs it back, so only a node that cold-starts during a WAN outage inside that window
  loses the pull. The same holds for a `keep-` tag the sweep deletes: its manifest is not held for
  `retention.delay` after the delete.
- **An index whose children are all missing goes after `gcDelay`, tagged or not.** zot prunes a
  sparse index none of whose children it stores once the index is older than `gcDelay`, 1h
  (`imageIndexHasStaleNestedManifests`). The tagger GETs the node-platform child in the same run in
  which it tags the index, so a pinned index always holds that child.
- **A tag name outside the count still goes.** Count-based tag removal ignores the delay
  (`removeTagsPerRetentionPolicy`, same file). The manifest survives under its `keep-` tag, but a
  pull of the removed name fails during a WAN outage. No workload pulls by tag alone, because the
  published bundle pins every image by digest.
- **A GET by tag asks upstream every time; a GET by a held digest does not.** The tagger resolves a
  tag from a pod's `imageID`, and asks zot only for a workload with no pod.
- **The tagger spends Docker Hub's anonymous quota on a first fill.** Docker Hub allows 100 manifest
  GETs an hour per address, shared with the nodes' own pulls, and each sync spends two.
  `zot_k8s_tagger_new_per_run` caps the syncs of digests zot lacks, per upstream and run.
- **Only the node platform's child is tagged.** zot syncs a child on its first GET, so tagging every
  child of an index would fetch platforms no node runs. Untagged children age out.
- **A revoked GHCR token costs a cache miss.** regclient refetches a token only once it believes the
  token expired, so it answers 503 for a token ghcr.io revoked early, where `ghcr-resume` refetched
  on any 401. containerd falls back to ghcr.io past a mirror error, so with the WAN up the pull
  still succeeds.
- **Only one credential may write to zot.** The old mirrors refused every push and delete, and zot's
  NetworkPolicy admits every host process and hostNetwork pod on either node. The operator ruled on
  2026-12-04 that zot requires a credential to write. zot's `accessControl` lets anyone read, and
  gives create, update and delete to one htpasswd user, whose password is the SOPS key
  `zot_writer_password`. The `zot-tagger` CronJob and a break-glass push use it. An init container
  hashes the password into the htpasswd file at pod start, so a rotation changes one value. zot
  v2.1.23 serves basic auth over plain HTTP, and an anonymous read still syncs on demand.
- **Reversing this means restoring the deleted roles and component from git history.**

## Governs

- `k8s/roles/zot/defaults/main.yml`: the `DECIDED:` marker above the retention counts.
