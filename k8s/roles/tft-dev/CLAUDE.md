# tft-dev — the route half of tft-dev.local

The LAN-only route to the TFT dev page. The backend is `homelab-tft-dev.service` on daniel-box
(`hosts/components/tft-dev/`), reached through a selector-less Service whose EndpointSlice
names `k8s_node_client_ip` (`scripts/renderer/builders/edge.py:host_service`). The page is the operator's
checkout of the TFT page's files around the live tft-assistant snapshots, and it reloads itself
within a second of an edit. `k8s/roles/tft-assistant/CLAUDE.md` says how to use it.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=tft-dev` gates the rollout
- **Route:** `tft-dev.local.<domain>` (LAN only), Authelia one_factor
- **Claims:** none (no PVC)
<!-- /generated_from -->

## Notable

- **LAN-only, by operator ruling.** `public_route: false` on the `tft-dev`
  entry in `k8s/services.yml` renders the `.local.` name alone.
- **Authelia is the only login.** `tft dev` checks nobody's identity, and its notes go to a
  scratch store that each restart empties.
- **The route shares tft-assistant's rate limit, `rate-limit-tft-assistant`.** The page asks for the
  same icons as the live one, and the edge's default burst refuses some of them on a first visit.
- `probe.py health tft-dev` finds no workload and skips. The verification is the page loading
  at `tft-dev.local.<domain>`.
- The route works only while ufw on daniel-box admits the port from the cluster (the `ufw:`
  rules in `hosts/components/tft-dev/component.yml`). A 504 from Traefik with the unit active
  is that rule, not the page.
