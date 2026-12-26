---
id: "0012"
title: A Deploy Waits for Healthy Pods
status: Accepted
date: 2026-08-20
governs:
  - "scripts/renderer/job_files/flux_soak.py#waits only while a gated alert is pending"
  - "scripts/renderer/job_files/flux_soak.py#W is this alone, by the operator"
---

# A Deploy Waits for Healthy Pods

## Status

Accepted.

Amended on 2026-10-17 (D5.3b3, #5426). A flux-owned tag no longer deploys through Ansible, so
the two gates below describe only the Ansible path. A flux-owned tag gates on the soak Job,
which the second paragraph of *Decision* describes. The rationale is unchanged: applying is
not shipping, and an unreadable signal fails closed.

Amended by [Each Host Has Its Own Package](0029-each-host-is-configured-by-its-own-package-not-ansible.md) on
2026-11-12. The decision stands for the Flux path: the soak Job and `promote.py verify` gate
every k8s deploy. Slices H7.53 to H7.57 removed the Ansible path, so these statements are
history. They stay as written:

- *Status*, "the two gates below describe only the Ansible path" and the first paragraph of
  *Decision*: no Ansible path remains. H7.53 deleted `scripts/deploy.sh`, H7.55 deleted
  `ansible/deploy.yml` and the other playbooks, and H7.56 removed ansible-core. The two
  gates survive as the soak Job's floor and as `probe.py health`, which `land.sh` runs after
  a promotion.
- *Context*, "An Ansible deploy applies manifests and returns": no Ansible deploy runs.
- The [Flux Deploys the Cluster](0020-flux-applies-the-cluster-from-a-promoted-artifact.md) amendment's "`deploy.sh` refuses a k8s tag with exit 5" and *Consequences*'
  "`--detach` returning is not a verified deploy": H7.53 deleted `deploy.sh`, its
  `--detach` flag and the `refuse_k8s_tags` check. A host change ships in the host's package
  ([Each Host Has Its Own Package](0029-each-host-is-configured-by-its-own-package-not-ansible.md)), and no setup-plane deploy is left to detach.
- *Governs*, "the shared rollout tasks" and `k8s/roles/manifests/files/flux_soak.py`:
  the soak Job's script is `scripts/renderer/job_files/flux_soak.py`, as the [Flux Deploys the Cluster](0020-flux-applies-the-cluster-from-a-promoted-artifact.md)
  amendment says. H7.57 accepted [Each Host Has Its Own Package](0029-each-host-is-configured-by-its-own-package-not-ansible.md), which records the result.

Amended on 2026-12-24. The operator ruled that the soak Job waits past W only while an alert
that can fail it is pending. W had been the longest hold among the changed services, up to
990 s; *Decision* states the rule that replaced it. The accepted cost: a crash or a fast alert
that starts after W pages but does not stop the deploy.

Amended on 2026-12-25. The operator ruled that W is 90 seconds, the scrape and evaluation
allowance alone. It had also held the `for:` that every service shares, 120 seconds, so every
promotion waited at least 210. In 29 days about 613 soaks passed and one failed, and that failure
was a crash older than the deploy. The soak still waits for a pending alert to the same limit. The
accepted cost is the one above, from 90 seconds on. The same change stopped the soak failing a
revision for a fault that predates it; *Decision* states the rule.

## Context

An Ansible deploy applies manifests and returns. Applying is not shipping: `kubectl apply`
succeeds the moment the API server accepts the object, long before a pod is running, and
often before the old one has gone away.

Two specific things made a naive "did it apply" check worthless here.

`kubectl wait --for=condition=Available` returns instantly, because a Deployment that already
has available replicas from the *previous* ReplicaSet satisfies the condition immediately. It
reports on the old pods.

And readiness flips a Deployment to Available before a bad liveness probe starts killing it,
so a rollout check on its own reports green on a workload that is about to crashloop.

## Decision

A deploy gates on two things, and both must hold. First, `rollout status` — not
`wait --for=condition=Available` — so the check follows the *new* ReplicaSet: observed
generation caught up, every replica updated, ready and available. Second, a stability soak:
no container restarted in the last 180 seconds.

An unreadable restart time counts as recent, so the gate fails closed.

A flux-owned tag gates on the soak Job instead (`docs/deploy/flux-deploy-plane.md`, *The soak Job*).
It runs once per promoted revision R and judges the services R changed:

- It anchors on each in-scope pod's first Ready time after R reached the cluster, and waits W
  past the latest one. W is the scrape and evaluation allowance, 90 seconds: long enough for a
  fault present at that first Ready to be a pending alert.
- At the end of W it passes, unless a critical or `verify="true"` alert that activated after R
  reached the cluster is pending. Then it waits until one such alert fires or none is pending.
  The wait ends at the longest `for:` among those services' rules plus the allowance, or later
  when an alert pending at the end of W needs longer to finish its own hold.
- It fails on a restart after first Ready, and on a critical or `verify="true"` alert that
  activated after R reached the cluster.
- It reports, and does not fail on, a restart of a container that was crash-looping before R and
  that R left as it was. When it cannot show both, it fails and says so.
- It fails closed on a missing Ready sample, a restart inside a scrape gap, or a pod it
  cannot map to a service.

Its verdict is the `flux/soak` commit status, which `promote.py verify` waits on. A `failure`
holds promotion, and for a revision that changes no snapshot role it also resets `prod` to
`last-good`.

## Consequences

**A workload with no readiness probe cannot be gated**, so those roles are denylisted from
auto-deploy rather than deployed blind. Some are unprobeable rather than merely probe-less —
a scratch image running an outbound loop has no listener, no shell, and therefore no possible
`httpGet`, `tcpSocket` or `exec` probe.

**A role's deploy rolls every workload it declares as an extra rollout**, not just the primary
one. The gate is role-level, so one edited template restarts the primary plus every extra
rollout — including stateful ones.

**A pod gate cannot see application-level breakage.** Nineteen dead Grafana panels rendered
nothing for 55 minutes behind a 1/1 pod with clean migrations and zero errors. Verifying a
deploy therefore means exercising the thing that changed, not only reading the gate.

**A rollout restart issued by the read-only ServiceAccount still reports success**, printing
the same "successfully rolled out" line a real one does. The command's own output is not
evidence that a write happened; live state is.

**A partial run is worse than no run** where ordering is load-bearing. An aborted
policies-first deploy leaves exactly the state the ordering exists to prevent — four routes
returned 5xx for 17 minutes.

**`--detach` returning is not a verified deploy.** It backgrounds the rollout wait, which is
most of the deploy.

## Amendment 2026-11-06: Flux replaces part of this

The operator approved [Flux Deploys the Cluster](0020-flux-applies-the-cluster-from-a-promoted-artifact.md) and
this note on 2026-11-06. The decision text above stays as accepted. [Flux Deploys the Cluster](0020-flux-applies-the-cluster-from-a-promoted-artifact.md) overtakes the
statements below, because every k8s `containers_list` entry is Flux-owned and
`ansible/deploy.yml` holds no k8s play.

- *Consequences*, "denylisted from auto-deploy": the `k8s_autodeploy: false` flag only stops
  Renovate from merging an image bump for that role unattended. `promote` and Flux apply every merged
  change, and the soak Job gates it.
- *Consequences*, "a role's deploy rolls every workload it declares as an extra rollout": no
  Ansible k8s deploy runs. The render code in `scripts/renderer/renderer_lib/restart.py` stamps
  a restart on each workload that reads a ConfigMap or Secret of its own render, less those its
  builder's `NO_RESTART` names.
- *Consequences*, "`--detach` returning is not a verified deploy": `--detach` applies to the
  setup plane and the Pi only, because `deploy.sh` refuses a k8s tag with exit 5.
- *Governs*, the Ansible gate in the shared rollout tasks: R4.7 deleted those tasks.
  `probe.py health` stays the gate that `land.sh` runs after a promotion.
- *Governs*, the Flux gate's path: the soak Job's script is
  `scripts/renderer/job_files/flux_soak.py`.

## Governs

`governs:` names two markers, the one on W's length and the one on the soak's wait past W. The gates themselves have no
single line. The Ansible gate lives in `scripts/diagnostics/probe.py health`
and in the shared rollout tasks. The Flux gate lives in
`k8s/roles/manifests/files/flux_soak.py` and in `promote.py verify`.
