# docs — the docs site, and why the build does not happen here

Serves the site Zensical builds from `docs/`
(`estate/vars.yml:docs_host_site_dir`), behind Traefik and Authelia
(`scripts/renderer/builders/edge.py:default_ingressroutes`), so the repo's runbooks, design documents
and generated reference pages are readable in a browser.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=docs` gates the rollout
- **Image:** `nginx/nginx-unprivileged` (`docs_k8s_image`)
- **Route:** `docs.<domain>` · `docs.local.<domain>`, Authelia one_factor
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Serves static files and nothing else** (an unprivileged nginx).
- **Host:** pinned to `daniel-box` (`docs_k8s_node`), because it bind-mounts that host's built
  site.
- **Serves:** `docs_host_site_dir` (`/home/<user>/docs-site`), read-only.
- **Public as well as LAN.** The role's `containers_list` entry sets no `public_route`, so
  the shared route renders both names. Everything
  under `docs/` is served, so what is excluded from the build is a publishing decision — see
  `mkdocs.yml`'s `exclude_docs`.
- **Authelia gates every path.** The route is one Host rule with no bypass prefix, so
  `/healthz` and `/build-info.json` sit behind Authelia too. A bypass prefix would put an
  unauthenticated endpoint on the internet. The readiness probe dials the pod directly, so it
  needs none.
- **Built by:** `scripts/docs/build_docs.py`, run by `homelab-docs-refresh.service`. **Not by this role** —
  a deploy renders manifests, it does not rebuild the site.
- Flux applies this tag only after the authelia and traefik Kustomizations are Ready. The
  Deployment is `RollingUpdate` with one replica, so a roll keeps one pod serving.
- **Its rollout.** The Kustomization's `wait` holds the rollout. The restart checksum the
  renderer stamps on the Deployment rolls the pod, so an nginx config edit reaches it. The
  site directory is the host package's (below).

## The build runs on the host, never in the pod

The pod holds no repo checkout, no `uv`, and no git credential. `scripts/docs/build_docs.py` runs the
reference generators and `zensical build` on `daniel-box`, which already has all three.

Getting the repo into a pod would mean either baking it into an image on every commit or giving
a container a deploy key. Neither buys anything: the one host that must have the checkout already
has it, and it is the same host the hostPath pins the pod to.

**Consequence:** a deploy of this role never changes what the site says. If a page looks stale
after a deploy, the cron is what to check, not the rollout.

## `docs_host_site_dir` sits outside the repo checkout deliberately

`/home/<user>/docs-site`, not `<repo>/site`.

`homelab-checkout-sync` fast-forwards the repo tree every 10 minutes. Serving a directory
inside that tree would mean a pull can replace files mid-request. The built site is derived
output with no reason to live under version control, so it lives beside it instead.

`scripts/docs/build_docs.py` builds into `site/` in its own checkout and syncs the result into place,
because `zensical build` clears its output directory first. Building straight into the served path
would blank the site on every run and leave it blank after any failure.

## Zensical builds it, and drops what it does not support

`docs/adr/0055-zensical-builds-the-docs-site.md` has the choice. Zensical reads `mkdocs.yml` and
ignores a `hooks:` entry or an unknown plugin without a warning, so a new build step is a Markdown
extension like `scripts/docs/_repo_links.py`. `scripts/docs/tests/test_site_extensions.py` builds
the real site and checks what both extensions add.

## The node pin is load-bearing

`nodeSelector: kubernetes.io/hostname: {{ k8s_primary_node }}`, which resolves to
`daniel-box` on prod.

hostPath is node-local. Unpinned, the pod can schedule onto `daniel-server`, mount a path that
does not exist there, and serve an empty tree. That failure reads as "the build is broken" rather
than as a scheduling mistake, which is the expensive kind of wrong.

The `hostPath` volume is `type: Directory`, not `DirectoryOrCreate`. kubelet would create a
missing path as root, and the build script runs as the unprivileged user, so it could then never
write into it. `hosts/components/docs-refresh/tmpfiles.d/homelab-docs-site.conf.j2` creates the directory
with the right ownership first, through the daniel-box host package, because a Flux-owned
role runs no task. The docs-refresh service runs `systemd-tmpfiles --create` on the file in
`ExecStartPre=`, and `systemd-tmpfiles-setup.service` applies it at boot.

## `/healthz` is answered by nginx, not from the mounted tree

The probe must not depend on the site being built: both probes dial `/healthz`
(`k8s/roles/docs/builder.py:deployment`), and nginx answers it with a fixed 200
(`k8s/roles/docs/templates/config/default.conf.j2`). A cluster brought up before the first cron run
has an empty `docs_host_site_dir`, and the right behaviour there is a 404 on `/`, not a
crashlooping pod — "the site is not built" is an operator problem, not a rollout failure.

## Verifying a change actually landed

Under Flux, `promote`'s `verify` gates the rollout. A merge a session lands with `land.sh` also
gets the health gate on every tag the promotion applied
(`scripts/deploy_tools/land_lib/promotion.py:gated_tags`). A Renovate automerge runs no
`land.sh`, so `verify` is its only gate.
`uv run python scripts/diagnostics/probe.py health docs` reads the pod and the route by hand too. It
cannot see whether the site rendered: the Authelia middleware answers with a 302 before Traefik
reaches nginx, so a green probe plus a working redirect proves nothing about content.

To check content, dial the Service directly and bypass the middleware. Read its ClusterIP with
`kubectl get svc docs -n homelab -o jsonpath='{.spec.clusterIP}'`, then pass the address
literally:

```bash
curl -s http://<clusterIP>:8080/ | grep -o "<title>[^<]*</title>"
```

## Born fenced

The pod template carries `netpol-baseline: enforced`, which
`tests/k8s/edge/test_netpol_baseline_labels.py` requires of every pod with no exemption. Traefik
is its only caller and the pod dials nothing at all — the site is built on the host, so the
container never fetches, clones or resolves. The `docs-egress` policy admits DNS alone
(`tests/k8s/edge/test_app_egress.py::test_an_app_without_the_internet_has_no_address_rule`).
