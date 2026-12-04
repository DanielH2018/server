# gluetun-test — the #10112 test of gluetun as the shared VPN sidecar

A throwaway role. It tests gluetun against #10112's four requirements, and the PR that closes
the issue removes the whole role. Nothing else calls it.

See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=gluetun-test` gates the rollout
- **Images:** `python` (`gluetun_test_k8s_image`), `qmcgaw/gluetun`
  (`gluetun_test_k8s_gluetun_image`), `lscr.io/linuxserver/wireguard`
  (`gluetun_test_k8s_endpoint_image`)
- **Route:** `gluetun-test.local.<domain>` (LAN only), no Authelia
- **Claims:** none (no PVC)
<!-- /generated_from -->

## Notable

- **Two Deployments, no credentials.** `gluetun-test-endpoint` is a WireGuard server that
  generates fresh keys on every start and NATs tunnel traffic to the internet
  (`k8s/roles/gluetun-test/files/endpoint.sh`). It drops tunnel traffic bound for the pod
  CIDR, the Service CIDR and the LAN. `gluetun-test` runs gluetun with the `custom` provider
  against it. No Mullvad key is used, so the live qbittorrent and slskd tunnels are untouched.
- **The pod judges itself.** No session can exec into a pod, so
  `k8s/roles/gluetun-test/files/driver.py` runs the test from inside the pod. It logs one
  `REQ<n> PASS|FAIL` line per requirement. It shares gluetun's process namespace, so it can
  SIGKILL gluetun. It shares gluetun's network namespace, so its probes take the path
  slskd's traffic would.
- **Phase A waits `gluetun_test_k8s_start_after_seconds`.** Phase B restarts gluetun on
  purpose. The landing's soak fails on a restart after the pod's first Ready, so the phases
  start only once the soak is over.
- **gluetun has no startupProbe here.** A gluetun that never connects still leaves the pod
  Ready. A gluetun failure then shows in the driver's log, never in another session's
  landing.

## Editing

- Manifests: `templates/`. The Service and the IngressRoute render from `k8s/templates/service-default.yaml.j2` and `k8s/templates/ingressroute-default.yaml.j2`, off the containers_list entry.
- Image pin, Renovate stance, resources and uid: `defaults/main.yml`.
