# pihole — LAN DNS resolver, running two instances

Pi-hole plus an unbound sidecar, deployed as two independent pods for deploy-time DNS
continuity (`tests/services/network/test_pihole_redundancy.py::test_two_instances_are_rendered`).

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=pihole` gates the rollout
- **Images:** `pihole/pihole` (`pihole_k8s_image`), `klutchell/unbound`
  (`pihole_k8s_unbound_image`)
- **Route:** `pihole.<domain>` · `pihole.local.<domain>`, Authelia one_factor
- **Claims:** `pihole-etc` (no backup (StorageClass longhorn-nobackup)), `pihole-etc-2` (no
  backup (StorageClass longhorn-nobackup))
<!-- /generated_from -->

- **The unbound sidecar** listens on
  `k8s/roles/pihole/defaults/main.yml:pihole_k8s_unbound_port` inside the pod; FTL owns `:53`
  in the shared network namespace.
- **The route is the web UI only** (port 80). LAN DNS itself is served on
  `k8s/roles/pihole/defaults/main.yml:pihole_k8s_lan_ip` (`dns_k8s_vip`), not through Traefik.
- **Persists:** two independent PVCs, `pihole_k8s_claim` / `pihole_k8s_claim_2`, one per pod
  — `/etc/pihole` is RWO/single-writer, so each instance gets its own rather than sharing
  (`tests/services/network/test_pihole_redundancy.py::test_instances_do_not_share_a_volume`).
  `k8s/roles/pihole/defaults/main.yml:pihole_k8s_storage_class`: every byte is derivable —
  `gravity.db` from `pihole_k8s_adlists`, `pihole.toml` from the `FTLCONF` env, `pihole-FTL.db` is query history, not state.

## Notable

- **Blocklist state is declared, not volume-seeded.** `pihole_k8s_adlists` and
  `pihole_k8s_regex_deny` are the declaration, and `k8s/roles/pihole/builder.py:verify` reconciles
  them into each FTL. `pihole-FTL.db` moves on every DNS query, so a seeded copy could never
  pass a quiescent-state verification.
- **The two Deployments render in separate Kustomizations on purpose.** Instance 1 is
  `deployment.yaml` in `pihole`, and instance 2 is `deployment-2.yaml` in `pihole-deferred`,
  both from `builder.py:deployment`. With
  both in one directory an image-pin bump changes both pod templates in the same second and the
  controller Recreate-cycles both instances: 52s of LAN DNS downtime, with both replacement
  pods failing their image pull against the resolver they had just replaced.
  `manifests_deferred_files: [deployment-2.yaml]` with `manifests_deferred_dir_name:
  pihole-instance-2` is the contract. `docs/edge/pihole-dns-continuity-record.md` records
  why the two instances must roll in sequence.
- **LAN reverse-DNS is forwarded to the router, with `server=` rather than `rev-server=`.**
  `templates/config/pihole-dnsmasq.conf.j2` forwards the zone `lan_subnet` implies to
  `lan_router_ip`, so PTR lookups for DHCP clients return the names the router leased them.
  Pi-hole's own `rev-server=` is deliberately unused: it is a Pi-hole-only directive FTL's
  parser could reject at startup — on both instances at once, leaving no resolver to fetch a
  fix through — and it also forwards a whole TLD, which would hand the `.lan` names the
  `host-record=` lines answer for to the router. ENFORCED by
  `tests/services/network/test_pihole_lan_reverse_forwarding.py`.
- **pihole-exporter reads `pihole_password` from this role's `pihole-env` Secret.** Its
  `defaults/main.yml` declares the Secret under `manifests_outside_secrets`, so a rotation moves the
  exporter's restart checksum annotation and Flux rolls it with this role's pods. Renaming
  `pihole-env`, or moving the password to another key, needs the same edit in that
  declaration; `k8s/roles/pihole-exporter/CLAUDE.md` names the test that refuses a
  drift.
- **Airflow's `dns_daily_rollup` reads the same key by name**
  (`k8s/roles/airflow/files/dags/dns_daily_rollup.py:PIHOLE_PASSWORD`). Its task pods start
  fresh each night, so a rotation needs no restart there, but a rename needs that edit too.
- **The pihole container keeps a writable root filesystem; unbound runs read-only.** Pi-hole's
  `start.sh` runs `setcap` on `/usr/bin/pihole-FTL` and exits when the write fails, unless
  `DNSMASQ_USER=root` runs FTL as root. The operator ruled on 2026-12-17 that FTL, the
  network-facing DNS parser, does not run as root, so the root stays writable; its call
  site's `writable_root` records that ruling.
- **unbound's run directory is a seeded emptyDir.** unbound rewrites its RFC 5011 trust anchor
  in `/var/unbound` after each root-key probe and calls `fatal_exit` when it cannot. The
  emptyDir hides the image's root hints and anchor, and the `scratch` image has no `cp`, so the
  `unbound-seed` init container, on the pihole image, copies the role's
  `k8s/roles/pihole/files/unbound/named.root` and
  `k8s/roles/pihole/files/unbound/root-trust-anchor.ds` in from `pihole-dns-config`. Refresh
  the hints when internic publishes a new `named.root`, and the anchor when IANA's
  `root-anchors.xml` adds or retires a root KSK: a pod start seeds from these copies, not from
  the image, so an image bump never refreshes them. The
  `unbound-run-dir-is-a-seeded-emptydir` row of
  `tests/k8s/rendered_properties/_volume_property_rows.py` holds both mounts.
- **`pihole_k8s_dns_cluster_ip` is a pinned ClusterIP**, immutable once bound — cluster DNS
  forwards there rather than to the LAN VIP, since the VIP is subject to
  `externalTrafficPolicy: Local`. Recreating the Service needs a new address chosen deliberately.

## Flux applies it

- **Flux applies pihole.** Its `containers_list` entry
  is in `k8s/services.yml`, so nothing applies it by hand, and a
  merged change reaches the cluster when `promote` publishes and verifies the next bundle.
- **Its restart.** `defaults/main.yml` sets `manifests_self_rollouts` because the renderer
  reads it to stamp the restart annotation on both instances.
- **The gravity reconcile is `k8s/roles/pihole/builder.py:verify`, a mutation Job.** It runs
  `files/pihole_gravity.py` against each FTL's v6 REST API, through the `pihole` and
  `pihole-2-web` Services, with the password from `pihole-env`. So it needs no `pods/exec` and
  no Role. It adds what is absent, sets `enabled` where it differs, reads the result back, and
  rebuilds gravity on both instances only after a change. FTL validates a regex before storing
  it, so an invalid pattern in `pihole_k8s_regex_deny` fails the Job rather than sitting unused.
  `k8s/roles/netpol-baseline/builder.py:pihole` admits its label, `app: pihole-gravity`, on
  port 80.
- **The one-at-a-time roll is Kustomization order.** Instance 1 renders in
  `pihole`, instance 2 in `pihole-deferred`, and `pihole-deferred` depends on `pihole` with
  `wait: true`. A shared ConfigMap edit moves the restart annotation the renderer stamps on
  both instances, and instance 2 rolls only after instance 1 is Ready. `pihole-verify` depends
  on `pihole-deferred`, so the reconcile meets two Ready instances.
  `tests/test_pihole_gravity.py` pins that order.
- **Its ready-endpoint check.** `wait: true` on `pihole` holds instance 1
  Ready and `wait: true` on `pihole-deferred` holds instance 2 Ready. `pihole-dns` selects both
  by `app: pihole`, so two Ready Deployments are two ready endpoints.
- **Observability's `PiholeLanAddressNotPinned` rule checks the pinned VIP.** The rule
  reads `pihole-dns`'s LoadBalancer ingress from kube-state-metrics, at `warning` with
  `verify="true"`, so the soak checks it on every revision. Its address is a literal, so moving
  `dns_k8s_vip` is an edit to that rule too.
  `tests/services/alert_rules/test_lan_address_rules_agree.py` holds the literal to the rendered
  Service.

## The sibling guard and its break-glass

- **The sibling check is `k8s/roles/pihole/builder.py:precheck`.** Under Flux,
  `pihole` rolls instance 1 whatever state instance 2 is in, and `pihole` cannot depend on
  `pihole-deferred` without a cycle. The renderer writes its Jobs to
  `pihole-precheck`, which `pihole` depends on
  (`k8s/roles/pihole/tests/test_pihole_precheck.py::test_pihole_waits_on_the_guard_for_longer_than_its_deadline`).
  `k8s/roles/pihole/files/pihole_sibling_guard.py:run` reads the
  EndpointSlices of `pihole` and `pihole-2-web`, which each select one instance
  (`k8s/roles/pihole/tests/test_pihole_sibling_guard.py::test_the_guard_reads_the_two_single_instance_services`).
  It fails while
  pihole-2 has no ready, non-terminating endpoint for 300s, so Flux holds `pihole` and instance 1
  keeps serving
  (`k8s/roles/pihole/tests/test_pihole_sibling_guard.py::test_a_sibling_with_no_ready_endpoint_holds_instance_1`).
  An endpoint with no `ready` condition counts as ready, as the API reads it
  (`k8s/roles/pihole/tests/test_pihole_sibling_guard.py::test_a_ready_sibling_lets_instance_1_roll`).
  It passes at once when `pihole` has no EndpointSlice at all, so a first apply
  cannot deadlock on an instance 2 that only `pihole-deferred` creates
  (`k8s/roles/pihole/tests/test_pihole_sibling_guard.py::test_a_first_apply_passes_without_reading_the_sibling`).
  An API read that gets no
  answer, a 429 or a 5xx is retried inside the 300s wait
  (`k8s/roles/pihole/tests/test_pihole_sibling_guard.py::test_a_transient_read_is_retried_inside_the_wait`).
  Its Role grants `get` and `list` on
  EndpointSlices in pihole's namespace (`k8s/roles/pihole/builder.py:precheck`).
- **The guard re-runs only on a revision that rolls instance 1.** Its name embeds a digest of
  instance 1's parsed Deployment, the shared ConfigMap and the `pihole-env` Secret's text. Both `precheck` and `verify`
  hash `manifests_documents['secret.yaml']`, the builder's Secret with each secret written as `${key}`,
  so a change to instance 2's Deployment alone keeps the name and reaches pihole-2 past a passed guard
  (`k8s/roles/pihole/tests/test_pihole_sibling_guard.py::test_the_guard_renames_exactly_when_instance_1_rolls`).
- **A failed guard also holds `pihole-deferred`**, which depends on `pihole`. A revision that
  rolls instance 1 and would also fix a down pihole-2 cannot reach it while the guard fails.
  Deleting the failed Job does not help, because Flux recreates it under the same name.
- **Break-glass: set `pihole_k8s_sibling_guard: false` in `defaults/main.yml`.** The
  render then holds no guard ConfigMap and no guard Job, `pihole-precheck` keeps only the guard's
  RBAC, and Flux prunes the failed Job. Merge that change, wait for the revision to reach
  pihole-2 and for pihole-2 to be Ready, then restore `true` in a second PR. The restore renders
  the same Job name as before the bypass, and the pruned Job is gone, so the guard runs fresh and
  passes against a serving pihole-2. Flux takes no `-e`, so the switch is a git revision, and the
  two PRs record when the guard was off.
  `k8s/roles/pihole/tests/test_pihole_precheck.py::test_the_default_renders_the_guard_job` and
  `k8s/roles/pihole/tests/test_pihole_precheck.py::test_the_break_glass_renders_no_guard_and_leaves_pihole_unheld`
  pin both renders.

## Editing

Adlists/regex: `k8s/roles/pihole/defaults/main.yml`.
