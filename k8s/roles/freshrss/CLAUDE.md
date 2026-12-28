# freshrss — RSS feed aggregator

FreshRSS with a small nginx feed-cache Deployment beside it
(`k8s/roles/freshrss/builder.py:feed_cache_deployment`). See repo-root `CLAUDE.md`.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=freshrss` gates the rollout
- **Images:** `lscr.io/linuxserver/freshrss` (`freshrss_k8s_image`), `nginx`
  (`freshrss_k8s_cache_image`), `python` (`k8s_python_image`)
- **Route:** `freshrss.<domain>` · `freshrss.local.<domain>`, Authelia one_factor
- **Claim:** `freshrss-config` (weekly -> B2 (default target))
<!-- /generated_from -->

- **The nginx Deployment `freshrss-feed-cache` is the feed cache.**
- **Both pods prefer daniel-server.** This role's ConfigMap embeds
  `files/nginx-feed-cache.conf`. Edit the cache conf / extensions HERE, then merge; `promote`
  applies it.
- **Port:** 80
- Flux applies this tag only after the authelia and traefik Kustomizations are Ready. The FreshRSS
  Deployment is `Recreate`, so a change that rolls it takes the service down briefly. The feed
  cache is a one-replica `RollingUpdate`.
- **The `freshrss-snapshot` Job snapshots `freshrss-config` before each revision applies**.
  The freshrss Kustomization depends on `freshrss-snapshot`, so a revision applies
  only after the snapshot is ready; `docs/deploy/flux-deploy-plane.md` lists the Job's checks. A
  failed revision that changes freshrss writes the stateful hold, and `promote` does not reset
  `prod`, because an image bump may already have migrated the config volume. Nothing
  reverts the claim on its own: the operator follows the revert runbook in
  `docs/recovery/drills/volume-snapshot-drills.md`. `k8s_autodeploy: true` still lets Renovate automerge the
  digest bump.
- **Its snapshot and rollout.** The `freshrss-snapshot` Job takes the pre-apply snapshot, and
  the Kustomization's `wait` holds the rollout. nginx rereads
  `conf.d` only on start. The restart checksum the renderer stamps on the feed-cache
  Deployment rolls nginx, so an edit to `files/nginx-feed-cache.conf` reaches it.

## Notable

- Keeps the zips of three FreshRSS extensions in `files/`: Karakeep button, Wallabag button,
  ToggleSidebar. The builder ships none of them; the installed copies live on `freshrss-config`.
  The settings snapshot names the two in use, Karakeep button and ToggleSidebar. No Wallabag
  runs here. FreshRSS keeps the `extensions_enabled` entry of a removed extension until another
  extension is switched off or on, and the check reads that entry as `drift`.
- **The Karakeep button posts from FreshRSS's PHP, not from the browser.** Its instance URL is a
  setting in the FreshRSS UI: `http://karakeep:3000`. Karakeep's `netpol_from` in
  `k8s/services.yml` admits FreshRSS for it.
- **FreshRSS reaches the feed cache, Karakeep, DNS and the internet, and no other private
  address**, through the `freshrss-egress` policy
  (`tests/k8s/edge/test_app_egress.py::test_the_named_pods_are_dns_and_the_apps_it_dials`).
  A feed on another private address needs a rule in that policy as well as its entry in
  the internal host allowlist. The policy does not select the feed cache.
- The nginx feed cache (`files/nginx-feed-cache.conf`) proxies a **fixed set of upstreams**, one
  `location` each. It is not a general outbound-feed proxy, so adding a feed means editing the
  nginx conf.
  - `/restofworld/` rewrites the unescaped `&dpr=` and `&crop=` in Rest of World's media URLs
    to `&amp;`. Without it FreshRSS rejects the feed as invalid XML. The rewrite stops working
    if the publisher changes those query parameters.
  - `/webhook/<id>` forwards a GET to n8n for the IDs in the SOPS key `n8n_feed_paths`, joined
    with `|`, and answers 404 for any other path
    (`k8s/roles/freshrss/tests/test_n8n_feeds.py::test_only_the_listed_webhooks_are_forwarded`).
    The IDs stay out of git. n8n's NetworkPolicy admits this
    pod and not FreshRSS. To add a feed, set the key again with every ID through `secret.py set`.
- **FreshRSS reaches the cache only through two settings in its own database.** Since FreshRSS
  1.30.0 an SSRF guard refuses private addresses, so the feed-cache is reachable only through
  these settings:
  - **Subscription URLs** use the FQDN `http://feed-cache.homelab.svc.cluster.local/...`. The
    guard resolves hosts with `dns_get_record`, which on this musl image ignores the pod's
    search domains, so the short name `feed-cache` fails as `Failed to resolve domain`.
  - **System configuration → internal host allowlist** holds that FQDN with the port, as
    `host:80`. The snapshot below pins it, so git records the value and the check reports
    drift.
- **The allowlist stays in the UI, not the `INTERNAL_HOST_ALLOWLIST` env var.** FreshRSS
  reads the env var with `getenv`, and a non-empty value overrides the UI field. The image
  `freshrss_k8s_image` pins starts php-fpm under `with-contenv` with `clear_env = no`, so the
  variable would reach a manual refresh as well as the cron. The env var would still depend
  on that LSIO setting, and an image bump can drop it without notice. The variable
  would then reach only the cron refresh again. If a manual refresh fails with
  `Failed to resolve domain` or a private-address refusal while the cron refresh works,
  check `clear_env` in `/etc/php85/php-fpm.d/www.conf` first.
- A site with no feed is subscribed through FreshRSS's own XPath scraping, not a new service.
  The `web-to-rss` skill finds the source, writes the rules and checks them with
  `scripts/freshrss/scrape_feed.py`. FreshRSS stores the rules in its SQLite database on the
  config volume, and the snapshot's `xpath` map records them in git.

## The root filesystem is read-only, and abc runs as uid 911

- **The `freshrss` container runs with `readOnlyRootFilesystem: true`.** The LSIO init
  detects the read-only root and skips its writes outside `/config` and `/run`. `/run` is a
  Memory emptyDir holding s6's state and `/run/nginx.pid`. `/tmp` is a disk emptyDir: the
  nginx temp paths in `/config/nginx/nginx.conf`, PHP's sessions and the cron refresh's log
  write there. Any other path a new image version writes needs its own emptyDir.
- **`/app/www` is an emptyDir seeded from the image.** `init-freshrss-config` moves
  `/app/www/data` and `/app/www/extensions` aside and symlinks each to
  `/config/www/freshrss/`. The `seed-app-www` init container
  (`scripts/renderer/builders/workload.py:seed_from_image_init`) copies the image's tree in
  first, so the init can make those symlinks. Without them FreshRSS would read the image's
  empty `data` directory instead of the volume.
- **abc keeps the image's uid 911, and `/config` is owned by 911.** On a read-only root the
  init skips the `usermod` that applies `PUID` and `PGID`, then re-owns `/config` to abc. The
  `config-check` init container therefore runs as 911 too. A writable root would chown
  `/config` back to the estate uid on its next start.
- **The feed refresh runs from the image's `/etc/crontabs/abc`.** The init cannot install a
  crontab on the read-only root, and the image ships none under `/defaults/crontabs`, so
  busybox crond reads the baked crontab. It runs `actualize_script.php` every 15 minutes. A
  ready pod does not show the refresh works: a feed's last-update time advancing does.

## The settings snapshot and its log-only check

FreshRSS writes its settings to `data/config.php` (system) and `data/users/<user>/config.php`
on `freshrss-config`. The role passes none of them, so a UI change is live state that a
volume restore silently reverts.

- **`k8s/roles/freshrss/defaults/main.yml:freshrss_k8s_app_config` records the settings
  that matter.** It lists `base_url`, the auth type, the internal host allowlist, the archiving limits and the refresh
  interval (`ttl_default`) as dotted paths. A path pinned to a value is the value git expects.
  A path pinned to null is recorded but its value is not yet known.
- **Its `xpath` map records each scraped feed's rules by feed name.** The check reads them
  from the `feed` table of `data/users/<user>/db.sqlite`, opened read-only, and prints one
  `user <name> xpath` line per user (`k8s/roles/freshrss/files/config_check.py:check_xpath`).
  A feed the map does not name prints its live rules under `unpinned`; copy them into the map
  to record them. A recorded feed missing from the database reads `absent`.
- **The `config-check` init container compares them on every pod start.** It runs
  `k8s/roles/freshrss/files/config_check.py` against the volume, read-only, and prints one
  `freshrss-config-check:` line per file. A pinned key that differs reads `drift` with the
  live and git values. A null key prints its live value under `unpinned`; copy that value
  into the snapshot to pin it. Read it with `kubectl logs deploy/freshrss -c config-check`.
- **It never writes, pages nobody and always exits 0**, so a parse failure cannot hold the pod
  down. It does not apply a value: change a setting in the UI, then update the snapshot.
- **It prints only the keys the snapshot names, and every feed's XPath rules.**
  `k8s/roles/freshrss/files/config_check.py:SECRET_SEGMENTS` refuses a snapshot path through the salt, the DB or SMTP settings, an extension's settings,
  a password hash or a token. A parse error names a string by its kind, never its text.
  From a feed's `attributes` it reads only the `xpath` key, because the rest can hold curl
  options with HTTP credentials, and a database error prints only the error's type.

## Editing

- Cache: `k8s/roles/freshrss/files/nginx-feed-cache.conf`, embedded into this role's ConfigMap
  (`k8s/roles/freshrss/builder.py:configmaps`). The extension zips beside it in
  `k8s/roles/freshrss/files/` reach no pod; the installed copies live on `freshrss-config`.
