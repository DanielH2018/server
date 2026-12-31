# peanut — UPS web dashboard (PeaNUT)

Web UI for the NUT UPS daemon. Reads `upsd` over the in-cluster `nut` Service
(`k8s/roles/peanut/builder.py:secret`) — it owns no
UPS state of its own; the physical UPS is USB-attached to daniel-server via the `nut` role
(`k8s/roles/nut/builder.py:deployment`).

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=peanut` gates the rollout
- **Images:** `brandawg93/peanut` (`peanut_k8s_image`), `alpine` (`k8s_alpine_image`)
- **Route:** `peanut.local.<domain>` (LAN only), Authelia one_factor
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Pinned `tag@sha256`**.
- **Port:** 8080
- **No PVC** — `/config` and `/app/config` are `emptyDir`, seeded at boot.
- **Secrets:** `peanut_username`, `peanut_password` (web UI login), `peanut_auth_secret` (signs
  the login session, so a login outlives a restart), `nut_ha_password` (upsd's read-only login,
  shared with Home Assistant, which PeaNUT uses to poll `upsd`) — see `k8s/roles/peanut/builder.py:secret`.
- **Rotating `peanut_password` or `peanut_username`** is operator-only.
  `docs/deploy/secret-rotation.md`, *Rotating a value the cluster reads*, has the steps.
  homepage's PeaNUT widget renders the same login from the same `homelab-cluster-vars` Secret,
  so the next promotion carries the rotation to both roles, and no hand deploy follows.
  `secret_rotation.py consumers peanut_password` prints both halves.

## Notable

- **`alpine` init container, not the app image**, seeds `/config/settings.yml` from the
  Secret (`k8s/roles/peanut/builder.py:deployment`) — PeaNUT's own image has no `cp`
  binary, so the pod fails with `StartError`.
- **`fsGroup: 1000`, no `runAsUser` pin.** The image's own non-root `node` user serves the
  page, so pinning a UID here would be an unrelated behavior change. `fsGroup` makes the
  `emptyDir`s writable as a supplementary group regardless of which UID the image runs as.
- **`auth.yaml` is regenerated every boot** from `WEB_USERNAME`/`WEB_PASSWORD` into the
  `peanut-config` `emptyDir`, beside the seeded `settings.yml`: the image sets
  `AUTH_FILE_PATH=/config/auth.yaml`. Without a writable `/config` the boot log still says
  "Initial user created", and the page opens on its set-up form while the pod reads Ready.

## Editing

- Manifest: `k8s/roles/peanut/builder.py:deployment` · Secret:
  `k8s/roles/peanut/builder.py:secret`
