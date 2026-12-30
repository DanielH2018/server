# karma — the alert UI over Alertmanager

See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=karma` gates the rollout
- **Image:** `ghcr.io/prymitive/karma` (`karma_k8s_image`)
- **Route:** `karma.<domain>` · `karma.local.<domain>`, Authelia two_factor
- **Claims:** none (no PVC)
<!-- /generated_from -->

## Notable

- **Karma replaces Alertmanager's own UI**, which has no route of its own and shows no severity
  until a group is expanded. Karma
  reads Alertmanager in-cluster, and `proxy: true` sends the silence writes its UI makes
  through the Karma pod, because a browser cannot reach the in-cluster URI.
  `k8s/roles/netpol-baseline/builder.py:alertmanager_callers` admits it.
- **Grafana gets no Alertmanager datasource.** Grafana admits a login at `one_factor`, and a
  Grafana Admin could silence every page through that datasource. A route that can silence a page
  needs `two_factor`.
- **A one-off planned window is a silence made here.** A recurring window belongs in
  Alertmanager's `time_intervals`, as the weekly reboot's does.
- **Both routes need `admins` at `two_factor`.** Karma can silence every page. The authelia
  role's hand-written rule pairs for `karma.local` and `karma.<domain>` admit `group:admins` and
  deny everyone else. The `karma.local` pair admits RFC1918 sources only. The public pair admits
  any source, since a Cloudflare request carries no LAN address. Without the public `deny`, a
  non-admin would fall through to the `*.<domain>` two_factor wildcard, which has no subject.
  The routes carry no `ClientIP` fence, because blackbox-exporter's ingress probe arrives from a
  pod address and a fence answers it 404.
  `tests/k8s/edge/test_route_gates.py::test_every_served_route_carries_forward_auth_or_a_reason`
  holds the routes, and
  `tests/services/authelia/test_authelia_access_tiers.py::test_a_user_outside_admins_is_denied_a_silence_ui`
  and `::test_the_public_silence_ui_admits_admins_only_from_any_source` hold the rules.
- **Severity colours and sort order come from `karma_severities` in `defaults/main.yml`.**
  A severity value the list does not carry shows as a grey chip and sorts after every ranked
  group. No test compares the list with the alert rules, so add a value here with the first rule
  that uses it.
- **Claude's test account reads Karma and cannot silence.** `claude_access` on the entry refuses
  its writes and names the two paths Karma's page reads with POST. When a Karma release moves
  a read to another POST path, add it to `post_reads` in `k8s/services.yml`.
- **Karma authenticates by the `Remote-User` header** that Authelia's forwardAuth sets, so a
  silence records who made it. `/health` bypasses that check, and both probes use it.
- **The default filters hide resolved alerts, the `blackhole` receiver** (`shadow` and `drill`
  alerts, and the `SystemdUnitsFailed` of a job that posts from its own hook), **and the `email` receiver.** Every email route continues from a
  discord route, so a critical would otherwise show twice, once per receiver. The Watchdog is
  a healthcheck filter: Karma hides it, and shows an error when it stops firing.
- **The alert history graph queries Prometheus through its Service.** Prometheus stamps its pod
  name on each alert's source link, so `history.rewrite` in the config replaces that address, and
  `k8s/roles/netpol-baseline/builder.py:prometheus_callers` admits Karma.
  - The graph counts re-fires, not firing time: Karma queries `changes(ALERTS_FOR_STATE[1h])`.
    An alert that fired once and stayed up shows an empty graph.
  - A Loki alert shows one red error bar, and Karma logs `History query failed` for it. Loki's
    ruler stamps a relative `/explore` link and serves no Prometheus API there. Rewriting that
    link to an empty `uri` skips the lookup but draws an empty graph, which reads as "never
    fired".
- **Karma reaches Alertmanager, Prometheus and DNS, and no other address**, through the
  `karma-egress` policy
  (`tests/k8s/edge/test_app_egress.py::test_the_named_pods_are_dns_and_the_apps_it_dials`).
  A second Alertmanager, or a `history.rewrite` target elsewhere, needs a rule in
  `k8s/roles/karma/builder.py:outbound`.
- **Homepage's Karma tile reads `/alerts.json` in-cluster** with the default filters copied
  into each request. The `homepage_widget: true` key on the karma entry admits homepage
  through Karma's fence. Karma proxies silence writes, so that fence also gives homepage a
  path to silence an alert.

## Editing

- Manifests: `builder.py`. karma renders through a builder and has no manifest template
  (`docs/deploy/homelab-render.md`, *A role's builder*). `manifests(ctx)` writes the ConfigMap
  and the Deployment, and takes the Service and the IngressRoutes from
  `scripts/renderer/builders/edge.py`, which reads the `k8s/services.yml` entry.
- Karma's config: `templates/config/karma.yaml.j2`, which `builder.py` embeds in the
  `karma-config` ConfigMap. The renderer's restart annotation rolls the pod on a change.
- To read one rendered file in a test, pass `tests/_k8s_render.py:render_role_template` the
  role and the file's name, such as `configmap.yaml`.
- Image pin, Renovate stance, resources, uid and severities: `defaults/main.yml`.
