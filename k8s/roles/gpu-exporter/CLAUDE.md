# gpu-exporter — GPU utilization per node, read from DRM sysfs

A DaemonSet serving `homelab_gpu_*` on `:9101`, one pod per node. The port is the `port` on
its `containers_list` entry, which the `gpu` scrape job's pod filter reads too
(`scripts/renderer/template_filters/scrape_jobs.py:entry_port`). It reads
`/sys/class/drm/card*` and turns what the kernel exposes into series
(`k8s/roles/gpu-exporter/files/gpu_exporter.py:discover_cards`). No Service, no route, no
secret, no volume (`k8s/roles/gpu-exporter/defaults/main.yml:manifests_exclude_files`). See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=gpu-exporter` gates the rollout
- **Image:** `python` (`gpu_exporter_k8s_image`)
- **Route:** none (no `templates/ingressroute.yaml.j2`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Flux applies it.** Its `containers_list` entry
  is in `k8s/services.yml`, so nothing applies it by hand, and a
  merged change reaches the cluster when `promote` publishes and verifies the next bundle. Its
  image-bump PRs therefore draw no `land-wait` and no `probe.py health` run.
- **Its rollout.** The Kustomization's `wait` holds the rollout.
  `k8s_autodeploy` gates no apply: Flux applies every merged change. It still
  decides whether Renovate automerges the image bump.
- **The render honours the role's `manifests_exclude_files`,** so the bundle holds no
  Service.

## The two nodes have different GPUs, so the exporter follows the pods

Measured 2026-09-10:

| Node | GPU | Driver | Card |
|---|---|---|---|
| daniel-box | AMD Phoenix3 (`1002:1900`) | `amdgpu` | `card1` |
| daniel-server | Intel TigerLake Iris Xe (`8086:9a49`) | `i915` | `card0` |

An `intel_gpu_top`-based exporter would instrument daniel-server, where
**no transcoding happens**. jellyfin and
tdarr both request `devic.es/dri`
(`tests/services/media/test_dri_resource_name_agrees.py::test_every_consumer_requests_the_same_resource_name`)
and both are scheduled on daniel-box, the AMD node. Both are pinned to `k8s_primary_node` by a required node affinity
(`k8s/roles/jellyfin/templates/deployment.yaml.j2`, `k8s/roles/tdarr/templates/deployment.yaml.j2`),
so a change to that pin moves them both.
Hence a driver-agnostic exporter that follows the pods.

## The utilization series is not the same series on both nodes

This is the one thing to know before writing a panel.

- **amdgpu** exposes `gpu_busy_percent`, a direct 0-100 gauge → `homelab_gpu_busy_percent`
  (`k8s/roles/gpu-exporter/tests/test_gpu_exporter.py::test_amdgpu_busy_percent_is_the_sysfs_value`).
- **i915 exposes no busy percentage in sysfs at all.** `intel_gpu_top` gets it from the perf
  PMU (`/sys/devices/i915/events/*-busy`), which needs `CAP_PERFMON` and a privileged pod. The
  unprivileged stand-in is `power/rc6_residency_ms`, a monotonic counter of milliseconds spent
  in the RC6 **idle** state → `homelab_gpu_rc6_residency_seconds_total`, a COUNTER whose
  complement is the busy fraction
  (`k8s/roles/gpu-exporter/tests/test_gpu_exporter.py::test_i915_emits_no_busy_percent`,
  `k8s/roles/gpu-exporter/tests/test_gpu_exporter.py::test_rc6_is_a_counter_and_busy_is_a_gauge`).

So a board covering both nodes plots two expressions, not one:

```promql
homelab_gpu_busy_percent / 100                                  # daniel-box
1 - rate(homelab_gpu_rc6_residency_seconds_total[5m])           # daniel-server
```

`homelab_gpu_frequency_mhz` is normalised to MHz on both — i915 reports MHz at the card,
amdgpu reports Hz through hwmon
(`k8s/roles/gpu-exporter/tests/test_gpu_exporter.py::test_amdgpu_frequency_is_converted_from_hwmon_hz_to_mhz`).

`homelab_gpu_info` is always 1, one series per card, labelled by driver. It exists so that "the
node has a GPU that reports nothing" is distinguishable from "the exporter is not reading
sysfs" — a flat zero looks identical to a broken read path otherwise
(`k8s/roles/gpu-exporter/files/gpu_exporter.py:card_samples`).

## Notable

- **Unprivileged**, unlike the `dri-device-plugin` DaemonSet it complements. Every file read is
  `-r--r--r--`, so the pod runs as 65534 with a read-only `/host/sys` and no capability.
- **Cards are discovered, never indexed.** The numbers differ per node and are not stable —
  daniel-box's `card1` node was created at a reboot.
- **`card[0-9]*` also matches connectors** (`card1-DP-1`, `card1-Writeback-1`). They are told
  apart by having no `device/driver` link, and `Path.resolve()` on a missing path returns it
  rather than raising — so the existence check comes first. Getting that wrong reported nine
  connectors as GPUs with the driver named `"driver"`; `test_discovery_rejects_connectors_that_match_the_card_glob`
  is the guard.
- **No Service, deliberately.** A ClusterIP in front of a 2-pod DaemonSet round-robins, so one
  scrape target would give one series flipping between two different GPUs. The `gpu` job uses
  pod discovery and labels each target with `origin: <node>`, like the `node` job.
- **The script rides in a ConfigMap the manifests carry**, so an edit to it rolls the
  DaemonSet without a hand-written annotation. The renderer stamps a restart checksum, a hash of
  that ConfigMap, on the pod template (`docs/deploy/flux-deploy-plane.md`, *Restart triggers*).
  That is why the builder writes no checksum annotation of its own.

## Editing

- Exporter: `files/gpu_exporter.py`. Tests: `tests/` (registered in `pyproject.toml`
  `testpaths`). `uv run python files/gpu_exporter.py --once --sysfs-root /sys` prints one
  exposition against the local node without serving.
- Manifests: `k8s/roles/gpu-exporter/builder.py`, which renders `configmap.yaml` and
  `daemonset.yaml` (`docs/deploy/homelab-render.md`, *A role's builder*). Scrape job: `job_name: gpu` in
  `k8s/roles/observability/templates/config/prometheus.yml.j2`.
