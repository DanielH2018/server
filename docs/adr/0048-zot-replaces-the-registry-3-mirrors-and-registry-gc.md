---
id: "0048"
title: zot replaces the three registry:3 processes and registry-gc, and a tagger holds the keep set
status: Accepted
date: 2026-12-04
governs:
  - "k8s/roles/zot/defaults/main.yml#zot's count-based retention plus `keep-` tags from the tagger"
---

# ADR-0048: zot replaces the three registry:3 processes and registry-gc, and a tagger holds the keep set

## Status

Accepted. The operator ruled "replace now" on
[#10099](https://github.com/DanielH2018/server/issues/10099) on 2026-12-04.

## Context

Three `registry:3` processes served the cluster's images: the push store `deploy/registry`,
`deploy/ghcr-mirror` for ghcr.io and lscr.io, and `deploy/dockerhub-mirror` for docker.io. Every
node's `registries.yaml` named the two mirrors, so a node kept a LAN copy of what it pulled and
could cold-start during a WAN outage.

distribution's proxy mode cannot expire what it caches safely. It counts a TTL from the fetch,
so any TTL deletes an image a pod still runs. Both mirrors therefore ran a zero TTL, and the
`registry-gc` host component pruned them offline once a week. It scaled each mirror to zero,
pruned the store against a keep set read from the cluster, garbage-collected, and warmed the
mirror again. That took about 3,900 lines: the script and its tests, the `ghcr-resume` sidecar
that resumes a cut GHCR blob, stamp files, a restore path and the `*ScaledToZero` alerts. It
also left a weekly window with each mirror down in turn.

A pilot ran zot v2.1.23 beside the live stack with no node using it. Its results are in two
comments on #10099.

- **Pulls:** ghcr.io, lscr.io and docker.io all passed, with digests preserved under
  `http.compat: docker2s2`.
- **Faults:** all seven rows of the cut and token fault table passed, given enough sync
  retries.
- **Break-glass:** a `flux push artifact` to a local repository on the same zot, a
  cosign-layout signature, and a `flux pull` all passed.

zot's count-only retention failed the keep set three ways:

- It deleted every digest-pinned revision.
- It deleted a named tag outside its count.
- It deleted the platform manifest under a tag it kept.

A tag rule matching `^keep-`, placed ahead of the count rule, fixed the first and third.
zot files each tag under the first rule whose pattern matches it, so a `keep-` tag takes no
count slot.

## Decision

zot replaces all three `registry:3` processes and `registry-gc`. It serves each upstream under
its own prefix (`ghcr/`, `lscr/`, `dockerhub/`), because it ignores containerd's `ns=`
parameter. Each node's `registries.yaml` reaches those prefixes through a k3s `rewrite`.
Retention is count-based, with `deleteUntagged`. A `zot-tagger` CronJob tags every live digest
and its node-platform child `keep-<digest>`, and removes the tags no workload names any more.
It replaces `registry-gc`'s keep set and its warm phase, because tagging a digest zot lacks
syncs it first. The migration runs as four slices, one landing each:

1. [#11376](https://github.com/DanielH2018/server/issues/11376): the `zot` role and the tagger.
2. [#11377](https://github.com/DanielH2018/server/issues/11377): built-image tag names and
   the sync retry ceiling.
3. [#11378](https://github.com/DanielH2018/server/issues/11378): both nodes' pull path and
   break-glass.
4. [#11379](https://github.com/DanielH2018/server/issues/11379): the old stack is deleted.

## Consequences

- **A newly pinned digest is safe before the tagger reaches it.** zot removes an untagged
  manifest only once it is older than `retention.delay`
  (`removeManifestIfOlderThan(..., ImageRetention.Delay)`, `pkg/storage/gc/gc.go` in v2.1.23).
  `zot_k8s_retention_delay` is set far above the tagger's interval.
- **A tag name outside the count still goes.** Count-based tag removal ignores the delay
  (`removeTagsPerRetentionPolicy`, same file). The manifest survives under its `keep-` tag, but
  a pull of the removed name fails during a WAN outage. Only the flux-owned built images run by
  tag (`scripts/renderer/renderer_lib/images.py:ghcr_text`). Slice 2 closes this.
- **A GET by tag asks upstream every time; a GET by a held digest does not.** The tagger
  resolves a tag from a pod's `imageID`, and asks zot only for a workload with no pod.
- **The tagger spends Docker Hub's anonymous quota on a first fill.** Docker Hub allows 100
  manifest GETs an hour per address, shared with the nodes' own pulls, and each sync spends two.
  `zot_k8s_tagger_new_per_run` caps the syncs of digests zot lacks, per upstream and run.
- **Only the node platform's child is tagged.** zot syncs a child on its first GET, so tagging
  every child of an index would fetch platforms no node runs. Untagged children age out.
- **A revoked GHCR token costs a cache miss.** regclient refetches a token only once it
  believes the token expired, so it answers 503 for a token ghcr.io revoked early, where
  `ghcr-resume` refetched on any 401. containerd falls back to ghcr.io past a mirror error, so
  with the WAN up the pull still succeeds.
- **Only one credential may write to zot.** Both mirrors refused every push and delete, and
  after the cutover zot's NetworkPolicy admits every host process and hostNetwork pod on
  either node. The operator ruled on 2026-12-04 that zot requires a credential to write.
  zot's `accessControl` lets anyone read, and gives create, update and delete to one htpasswd
  user, whose password is the SOPS key `zot_writer_password`. The `zot-tagger` CronJob and a
  break-glass push use it. An init container hashes the password into the htpasswd file at
  pod start, so a rotation changes one value. zot v2.1.23 serves basic auth over plain HTTP,
  and an anonymous read still syncs on demand.
- **Reversing this before slice 4 lands means pointing `registries.yaml` back at the mirrors.**
  After slice 4 it means restoring the deleted roles and component from history.

## Governs

- `k8s/roles/zot/defaults/main.yml`: the `DECIDED:` marker above the retention counts.
