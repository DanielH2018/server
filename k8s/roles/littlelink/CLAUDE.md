# littlelink — the public link-in-bio page

`timothystewart6/littlelink-server`, a Next.js link-page server configured entirely by the `env:`
list in `k8s/roles/littlelink/builder.py:page_env`: the name, bio, avatar and buttons.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=littlelink` gates the rollout
- **Image:** `ghcr.io/timothystewart6/littlelink-server` (`littlelink_k8s_image`)
- **Route:** `www.<domain>` · `www.local.<domain>`, no Authelia
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Digest-pinned** so a k8s rollout re-pull can't silently change what
  runs; the `:latest` tag is kept alongside the digest so Renovate's `k8s-defaults` manager
  still tracks it.
- **Renovate may automerge its image bump because** it is stateless (`RollingUpdate`, no PVC), digest-pinned
  and readinessProbe-backed.
- **The pod reaches the internet and DNS, and no private address**, through the
  `littlelink-egress` policy
  (`tests/k8s/edge/test_app_egress.py::test_a_public_address_is_admitted_and_a_private_one_is_not`).

## Editing

- Image bump: `k8s/roles/littlelink/defaults/main.yml` (`littlelink_k8s_image`).
