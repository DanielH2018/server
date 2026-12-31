---
name: web-to-rss
description: Subscribe FreshRSS to a blog or site that has no RSS feed by scraping it — find a hidden feed, else write FreshRSS XPath rules, check them against the live page, and hand over an OPML to import. Use when a site "doesn't have RSS", when the user wants to follow a blog, or when a scraped feed stops updating or shows an XPath error.
---

Turn a site without a feed into a FreshRSS subscription. FreshRSS (`k8s/roles/freshrss/`)
does the scraping itself on every refresh, so no new service is needed. This skill produces the
scraping rules and proves them before anyone imports them.

`scripts/freshrss/scrape_feed.py` does the mechanical parts. Its two subcommands end on a
machine line: `DISCOVER: verdict=…` and `CHECK: feeds=… failed=…`.

## 1. Discover the source

```bash
uv run python scripts/freshrss/scrape_feed.py discover <url>
```

Pass the page that lists the posts (`…/blog`, not the home page). The verdict picks the branch
(`scripts/freshrss/tests/test_scrape_feed.py::test_discover_picks_the_cheapest_source`):

| Verdict | Meaning | Next |
|---|---|---|
| `feed` | The site publishes a feed, advertised or at a common path (`scripts/freshrss/scrape_feed.py:FEED_PATHS`) | Give the user the feed URL to subscribe to normally. Stop here. |
| `html` | The page's static HTML holds the post links | Step 2a |
| `sitemap` | The post list is rendered by JavaScript, but the sitemap lists the posts | Step 2b |
| `none` | Neither | Step 2c |

## 2a. Rules for a static post list (`HTML+XPath`)

Fetch the page with `curl -sL` and save it to the scratchpad, then read the markup around one
post link. FreshRSS evaluates `xPathItem` against the page, and every other rule against each
matched item. All rules are XPath 1.0.

- **Item:** the repeated element that wraps one post. Match a hashed CSS-module class by prefix,
  `//section[contains(@class,'Blog_post')]`, because the suffix changes when the site rebuilds.
- **Title:** `normalize-space(.//h2/a)`.
- **Uri:** make it absolute in the XPath
  (`scripts/freshrss/tests/test_scrape_feed.py::test_broken_rules_are_flagged`); FreshRSS's
  docs do not say it resolves relative links.
  `concat(substring('https://site', 1, N * not(starts-with(.//a/@href, 'http'))), .//a/@href)`,
  where N is the length of `https://site`.
- **Uid:** the same expression as Uri. Without one, FreshRSS hashes the item, and a changed
  title or date posts it again
  (`scripts/freshrss/tests/test_scrape_feed.py::test_unparseable_dates_and_missing_uid_are_warnings_not_failures`).
- **Timestamp:** the date text, cut with `substring-before()` if it shares an element with
  other text. FreshRSS reads it with `strtotime()`; add `frss:xPathItemTimeFormat` (PHP
  `DateTime::createFromFormat`) only when strtotime cannot read it.
- **Author, Content:** optional; use them when the list shows a byline or a summary.

## 2b. Rules from the sitemap (`XML+XPath`)

The sitemap uses a default namespace, so every step uses `local-name()`. The template, with the
blog path filled in:

```
xmlUrl="https://site/sitemap.xml"
frss:xPathItem="//*[local-name()='url'][contains(*[local-name()='loc'],'/blog/') and not(contains(*[local-name()='loc'],'/blog/category')) and substring-after(*[local-name()='loc'],'/blog/') != '']"
frss:xPathItemTitle="translate(substring-after(*[local-name()='loc'],'/blog/'),'-/',' ')"
frss:xPathItemUri="string(*[local-name()='loc'])"
frss:xPathItemUid="string(*[local-name()='loc'])"
frss:xPathItemTimestamp="string(*[local-name()='lastmod'])"
```

Exclude every listing path the sitemap carries under the blog (categories, tags, pages). The
`!= ''` test drops the blog's index page, and the `/` in `translate()` drops the trailing slash
some sites put on every URL. Tell
the user the two costs: titles are URL slugs, and `lastmod` is the CMS edit time, not the
publish date.

## 2c. No usable source

Say so, and name what the site needs: a headless-browser scraper such as changedetection.io,
which this homelab does not run. Adding it is a new k3s service (`new-k8s-service` skill,
`.claude/skills/new-k8s-service/SKILL.md`), so
ask before starting one. Do not write rules against a page whose raw HTML lacks the posts.

## 3. Write the OPML and check it

Write the outlines into an OPML file in the scratchpad: the `frss` namespace is
`https://freshrss.org/opml` (`scripts/freshrss/scrape_feed.py:FRSS`), and each feed is one
`<outline text=… type="HTML+XPath"|"XML+XPath" xmlUrl=… htmlUrl=… frss:xPathItem…=…/>`
(`scripts/freshrss/scrape_feed.py:SCRAPE_TYPES`). Then:

```bash
uv run python scripts/freshrss/scrape_feed.py check <file.opml> --sample 3
```

Done when it prints `failed=0` and the sampled items read right: real titles, links that open
the post, plausible dates. An `error:` line is a broken feed
(`scripts/freshrss/tests/test_scrape_feed.py::test_broken_rules_are_flagged`); fix the rule
and re-run. A `warning:` line is a cost to tell the user, not a blocker
(`scripts/freshrss/tests/test_scrape_feed.py::test_unparseable_dates_and_missing_uid_are_warnings_not_failures`).

## 4. Hand it over

Send the OPML with `SendUserFile`. The user imports it in FreshRSS under Subscription
management → Import / export, then marks the new feeds read, because the first refresh
delivers every post on the page as unread. Importing into the user's FreshRSS yourself changes
their account, so ask first.

Then record the rules in git. After the next FreshRSS pod start, the `config-check` log
(`kubectl -n homelab logs deploy/freshrss -c config-check`) prints the new feed's rules under
`unpinned` on its `xpath` line. Copy them into the `xpath` map of
`k8s/roles/freshrss/defaults/main.yml:freshrss_k8s_app_config`, keyed by the feed's name, in
a PR. A later edit to the rules in the UI reads as `drift` there.

## A scraped feed stopped updating

The site changed its markup. Ask the user to export the feed from FreshRSS (Subscription
management → Import / export → Export), then run `check` on that file. The `error:` line names
the rule that broke (`scripts/freshrss/scrape_feed.py:check_outline`). Redo step 1, because the site may publish a feed or have moved its
posts behind JavaScript.
