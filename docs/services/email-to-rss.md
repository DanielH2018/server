# Email to RSS

Email to RSS turns email newsletters into RSS feeds. It runs as a Cloudflare Worker, outside the
cluster. The admin UI is at <https://email-rss.daniel-hunter.com/admin>.

The code lives in its own repository, the fork <https://github.com/DanielH2018/Email-to-RSS> of
`yl8976/Email-to-RSS`, so local patches have somewhere to land. This repo holds only this page and
the probe that watches the Worker.

## A newsletter stopped

1. Open the [admin page](https://email-rss.daniel-hunter.com/admin) and look at the feed's *Emails*.
1. If the mail is there, the fault is in FreshRSS. Compare the feed's address in FreshRSS with the one
   the admin page shows, because *Make a New Address* replaces it.
1. If the mail is not there, check that the newsletter still sends to the address the feed shows, then
   the feed's *Allowed senders*.
1. If both are right, read ForwardEmail's log, or run `npx wrangler tail --env production` in a clone
   of the fork while a mail arrives. A refused mail answers 404 when no feed has that address, and 403
   when the sender is not allowed.

## Change and deploy the Worker

**The fork's CI deploys the Worker.** `.github/workflows/ci.yml` in the fork runs the `vitest` suite
and a dry-run bundle on every pull request. A push to the fork's `main` deploys with
`wrangler deploy --env production`, then checks that `/admin/login` answers. To redeploy without a
code change, run that workflow by hand from the fork's Actions tab. The fork's README section
*Continuous deployment* lists the three repository secrets the deploy job reads.

**Renovate opens the Worker's dependency updates.** The fork's `renovate.json` groups minor and patch
updates into one PR. Renovate merges that PR once CI is green and the release is 7 days old. Major
updates open their own PRs, which wait for a person. Every merge deploys the Worker. The file sets
`forkProcessing`, because the hosted Renovate app skips a fork without it.

**`wrangler.toml` is in neither repository.** It holds the KV namespace ids and the routes. The fork
is public and gitignores the file, so the deploy job writes it from the fork's `WRANGLER_TOML`
secret. To change it (a `compatibility_date` bump, for example), edit a local copy, store the whole file in
that secret again and run the workflow. The workflow leaves the routes out, so a new hostname also
needs `npm run deploy` once from a local clone. With no copy left, copy `wrangler-example.toml` in a
clone, fill in the namespace ids that `npx wrangler kv namespace list` prints, and take the other
values from step 5 below. `[env.production]` needs `workers_dev = false`, or the deploy job refuses
the file.

`ADMIN_PASSWORD` is a Worker secret stored in Cloudflare, and a deploy keeps it. To rotate it, rerun
step 6 of the setup below from a local clone.

## Check a change

- `wrangler kv key list` and the other `kv` subcommands read the local simulator by default. Pass
  `--remote` to read the production namespace. Without it an empty result means nothing.
- The RSS response carries `Cache-Control: max-age=1800` (`src/routes/rss.ts` in the fork), so a
  feed fetched right after a deploy can be up to 30 minutes old. Add a query string to bypass the
  cache.

## Monitoring

The `blackbox-extra` scrape job probes <https://email-rss.daniel-hunter.com/admin/login> for a
2xx. `k8s/roles/observability/templates/config/prometheus.yml.j2` declares the target
`service: email-to-rss`. The probe shows that the Worker is routed and its script runs. Nothing
monitors the ingest path (mail through ForwardEmail, KV writes), so a silent stop in newsletter
delivery shows only as feeds going quiet.

## Set up the Worker

This is done once. It needs the Node.js version that the fork's `ci.yml` names (wrangler refuses
anything older than 22.19), a Cloudflare account, a ForwardEmail account and a domain
managed in Cloudflare DNS.

1. Clone the fork.
2. Run `npm ci` in the clone. The fork commits `package-lock.json`; `npm ci` installs exactly what
   it records, where `npm install` may rewrite it.
3. Authenticate with Cloudflare: `npx wrangler login`
4. Create KV namespaces manually (setup.sh has a bug with namespace title matching):
   `npx wrangler kv namespace create EMAIL_STORAGE`
   `npx wrangler kv namespace create EMAIL_STORAGE --preview`
5. Copy wrangler-example.toml to wrangler.toml and fill in:
    - compatibility_date: today's date (YYYY-MM-DD)
    - KV namespace IDs from step 4
    - DOMAIN: daniel-hunter.com
    - routes: email-rss.daniel-hunter.com (subdomain required — root domain has existing A records)
6. Set admin password: `npx wrangler secret put ADMIN_PASSWORD --env production` (confirm worker
   creation when prompted)
7. Deploy: `npm run deploy`. Every later deploy runs from the fork's CI.

### DNS records

Cloudflare DNS for `daniel-hunter.com` needs:

- MX  @  mx1.forwardemail.net  (priority 10)  — email reception via ForwardEmail
- MX  @  mx2.forwardemail.net  (priority 10)
- TXT @  v=spf1 -all  — the domain sends no mail
- TXT @  `forward-email=https://email-rss.daniel-hunter.com/api/inbound`  — webhook to Worker

### `DOMAIN` and the Worker hostname differ

Mail arrives at the root domain (`daniel-hunter.com`), and the Worker is routed on a subdomain
(`email-rss.daniel-hunter.com`), so the two cannot be one value. `DOMAIN` is `daniel-hunter.com` and
scopes only the generated email addresses. Feed URLs do not come from it: `admin.ts` and `rss.ts`
build `site_url` and `feed_url` from the request origin, so URLs copied from the admin UI are
correct.
