# smartctl-exporter — NVMe SMART readings as Prometheus series, one pod per node

A DaemonSet serving `smartctl_device_*` on the `port` of its `containers_list` entry, which the
`smartctl` scrape job's pod filter reads too. No Service, no route, no secret
(`k8s/roles/smartctl-exporter/builder.py:OMITTED_DEFAULTS`). It is a role of its own because
its container is privileged. The alert rules are
`k8s/roles/observability/files/rules/smart.yaml`, and they are the only alerts on a failing
drive. homelab-mcp's `disk_health` tool and Airflow's `smart_daily_rollup` read the same series.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=smartctl-exporter` gates the rollout
- **Image:** `prometheuscommunity/smartctl-exporter` (`smartctl_exporter_k8s_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

## Notable

- **A failed read keeps the last one.** When `smartctl` fails, the exporter serves the previous
  reading with no age metric: the target stays up and the drive still reads as passed.
  `DriveReadingsFrozen` catches it through bytes written, which a drive in use always moves.
- **It reads `/dev/nvme0` only** (`k8s/roles/smartctl-exporter/builder.py:DEVICE`). A scan would
  also open Longhorn's iSCSI disks. A second drive needs its own `--smartctl.device`.
- **The `smartctl` job sets `instance` to the node name and no `origin`.** An `origin` would let
  daniel-server's pod hold up the `origin="daniel-server"` floor of `ScrapeTargetsMissing`.

## Editing

- Manifests: `builder.py`. Image pin, Renovate stance, poll interval and resources:
  `defaults/main.yml`.
