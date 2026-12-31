# Homepage Widgets and Layout

Homepage is the dashboard: a `Services` column of tiles with live stats beside a calendar with link
tiles under it. The files under `k8s/roles/homepage/templates/config/` define it, and Flux applies
a merged change. This page says what to check when you change a tile, how the layout works and what
each widget reads.

`k8s/roles/homepage/CLAUDE.md` holds the rules for editing the role.

## Rules for a config edit

Most mistakes here render, deploy and leave the pod 1/1. Look at the page after a change.

- **A widget's credential goes in `key:`, never in `url:`.** Each widget's `proxy.js` logs the full
  request URL on any non-2xx answer, so a credential in a query string reaches the pod log and Loki
  when the target is down. ENFORCED by
  `tests/services/homepage/test_homepage_widget_urls_carry_no_credentials.py`.
- **`kubernetes.yaml.j2` keeps `ingress: false`.** `mode: cluster` turns Ingress discovery on unless
  the file says otherwise: upstream's `ingress-list.js` reads a missing `ingress` key as true. The
  role's ClusterRole grants no such read, so each page load would log an RBAC denial that buries
  real widget errors. The cluster routes with `IngressRoute` objects and has no `Ingress` object, so
  a grant would list nothing. No test holds the two halves together.
- **A widget that calls a ClusterIP needs `homepage_widget: true` on the target's entry.** The
  namespace baseline admits Traefik and Prometheus, so the call is denied by default and the tile
  fails as a widget-proxy error. The key adds homepage to the target's fence, so a widget also
  deploys that fence. `homepage_widget_url` builds a URL only for an entry that carries the key
  (`scripts/renderer/template_filters/homepage_tiles.py`), ENFORCED by
  `tests/services/homepage/test_homepage_tiles_filter.py`. The Headlamp, Pi-hole, qBittorrent,
  Lidarr, Radarr and Sonarr widgets are the exceptions: they read Prometheus, whose fence names
  homepage (`k8s/roles/netpol-baseline/builder.py:prometheus_callers`).
- **A layout entry matches a group by NAME.** `layout:` in `settings.yaml.j2` and the group headings
  in `services.yaml.j2` must agree. A layout key that names no group does nothing. A group with no
  layout key renders below every laid-out group, one column wide. Neither logs an error.
- **`fields:` picks a widget's blocks, and Homepage drops an unknown name silently.** The valid
  names are the `label="<type>.<name>"` list in `src/widgets/<type>/component.jsx` upstream, not the
  labels the tile shows. Some tiles take their blocks from elsewhere; see *Stat blocks*.
- **A tile's `href` comes from the entry's `hostname`** through `homepage_href`. The tiles stay
  hand-placed, because their order is part of the measured layout.
- **The tile list is CURATED, not a list of what is routed.** Nine routed link tiles are absent
  because the operator does not want them. Do not add them by comparing `services.yaml.j2` with
  `containers_list`. `livesync` is absent for another reason: it has no IngressRoute.
- **The Longhorn widget is configured across TWO files.** `providers.longhorn.url` in
  `settings.yaml.j2` holds the connection, and `widgets.yaml.j2` holds only the display options. A
  `url:` written beside those options is ignored: the pod logs `<longhorn> Missing Longhorn URL` on
  every refresh and the tile renders empty.

### Block headings are renamed in CSS

Config cannot change a block's heading. `block.jsx` renders `t(label)`, a lookup in a translation
file baked into the image. `custom.css.j2` hides the original text and writes the replacement as
`::after` content, for Speedtest and UPS.

- The rules match a tile by `href`, so a reorder cannot mislabel one.
- The block index within a tile is positional and must agree with the widget's `fields:` order.
- The rename uses `font-size: 0` and not `visibility: hidden`, so the new text sizes the box. The
  longer original text can wrap and make its whole grid row taller.
- A widget that takes a `label:` per block (`customapi`, `prometheusmetric`) names its blocks in
  config and needs no rename.

## The layout

### The Top Row grid

The two `Top Row` columns are separate grids, so nothing aligns them by itself. The wrapper that
gethomepage puts between a group and its list carries Tailwind's `block!`. It can never be a flex
container and the list can never be a flex item, so no flex or grid chain works.

`custom.css.j2` instead makes the group a flex column, lets the wrapper grow as a block and gives
the list `height: calc(100% - 0.75rem)`. It splits that height into eight equal `minmax(0, 1fr)`
tracks with the same `0.75rem` gap as the Services grid. The calendar spans five tracks, and each of
the three link rows below it takes one. No value is a pixel constant, so the layout holds for
wrapped titles and every width. A Services group with a different row count needs twice that many
tracks, and the calendar spans all but one track per link row.

- **Every link tile under the calendar carries `contain: size`, as the calendar does.** The tracks
  are `1fr`, so without it the tallest tile sets every track's height and the column overshoots the
  Services column.
- **Scope the selectors to the inner group.** `Top Row` is itself a `div.services-group` around the
  two columns, so a plain `:has(#my-calendar)` also matches it and reaches the Services list. The
  file uses `:has(> div > ul > #my-calendar)` and `:has(> #my-calendar)`.

The Calendar group is five columns wide. Its fifteen link tiles fill three rows, icon only:

1. Gmail, YouTube, Reddit, Twitter, Jellyfin.
1. GitHub, AniList, tactics.tools, TFT Assistant, Grafana.
1. n8n, code-server, Deploy, Artifacts, Docs.

Each name and description is hidden in CSS and stays in `services.yaml.j2`, because Homepage's
`quicklaunch` search reads both. The name is clipped to one pixel, so a screen reader still reads
it, and under 768px it shows below the icon. Deploy, Artifacts and Docs carry an `id:` that starts with
`calendar-tool-`, and each icon's colour matches its UI's favicon.

### Below 1024px the layout has its own rules

Homepage gives the Calendar group its five columns from 1024px only, and stacks the two `Top Row`
columns below 768px. Two media queries at the end of `custom.css.j2` cover the widths under those:

- **Under 1024px** the links keep rows of five, so the eight tracks still fit them.
- **Under 768px** no Services column sits beside the calendar to take a height from. The calendar
  and the links take their own height and come first, and the footer goes back under the page.

### The calendar list item is sized by its grid tracks, never left at `auto`

The card carries `height: 100%`, which resolves only against a definite `<li>` height. A stretched
grid item is definite. An `align-self: start` item computes to `auto`, so the card takes its content
height, a `max-height` clamps only the `<li>`, and the card paints over the first row of links.
`minmax(0, 1fr)` tracks keep a long event list from growing the `<li>`.
`document.elementFromPoint` cannot see the overlap, because the links' stretched anchors win the hit
test. Compare `card.getBoundingClientRect().bottom` with the `<li>`'s.

### A bookmark group cannot be laid out inside `Top Row`, at any depth

gethomepage (measured on v1.13.2) drops a bookmark group out of `Top Row` and renders it last at
full width. Nothing logs it and every repo check stays green. The personal links are therefore
SERVICE tiles in the `Calendar` group of `services.yaml.j2`. `bookmarks.yaml.j2` is an empty list,
and there is no `Bookmarks:` layout entry. `#my-calendar { grid-column: 1 / -1 }` spans the calendar
across the group.

### A group's `columns:` is derived from its tile count

A count that the columns do not divide leaves an orphan on the last row. In `Top Row` it also makes
the Services column taller than the Calendar column. When you add or remove a tile, check that the
count divides, and measure in the browser: `getBoundingClientRect` on `ul.services-list` gives the
column height.

The groups split by WIDGET, not by topic. A widget tile is several lines tall and a link tile is one
line, so a group with both has ragged holes. `Services` holds every widget tile except the calendar,
and the link tiles sit under the calendar.

### An icon-only tile stretches its name anchor, rather than hiding it

gethomepage renders a tile's name in its own `<a>` with the same `href` as the icon. Hiding that
anchor leaves only the small icon clickable. `custom.css.j2` instead stretches the anchor over the
card (`position: absolute; inset: 0`) and hides only the name text. Verify with
`document.elementFromPoint` at a tile's centre and its four edges.

## The page fits the side monitor with no scroll

The operator keeps the dashboard on a side monitor whose browser window is 1536x779 CSS pixels at a
1.25 device pixel ratio with an 18px root font (measured 2026-12-02). Every height on the page is in
`rem`, so it renders 1.125 times taller than in a default-font browser. The page is 702px tall at
that size. Three things keep it there:

- **Twelve Services tiles in four rows.**
- **No group headings.** `custom.css.j2` hides the `Services` and `Calendar` collapse buttons.
- **The footer is a fixed corner badge** from 768px up, with its version, update notice and refresh
  button.

The calendar shows two weeks: the week of the picked day and the week after it. The month view draws
its 42 days in one wrapping row with no element per week, so `custom.css.j2` has one rule per
possible week. The picked day is the only button with the class `bg-black/10`. The button without
`calendar-day-hover` is today, not the picked day.

Two picks show something else, because Homepage does not draw the row they need:

- A day in the grid's sixth row, such as May 30, 2027, shows its own week alone. Clicking a June day
  in that row redraws the grid from June, which brings the next week into view.
- January 1 and January 2, 2027 are missing from Homepage's grid, so picking either shows January 3
  to January 16.

The second week leaves less room for the picked day's events, so the list scrolls sooner.

To check a change against the monitor, size a `homelab-ui` page to 1536x779, add
`html { font-size: 18px }`, and compare `#inner_wrapper`'s `scrollHeight` with its `clientHeight`.
The page itself never scrolls: `#inner_wrapper` does.

## Stat blocks

Every widget shows one or two stats, at the operator's request. `custom.css.j2` lays the blocks out
by count: one spans the full width, two or four wrap two to a row, and three span one row. A widget
whose count changes moves between these by itself.

- **A clipped widget is invisible to a check on the tile's `<li>`.** A row of blocks wider than the
  card is cut off with no error, because the `div.service-card` inside the `<li>` clips it. The
  `<li>`'s own `scrollWidth` reads clean. Test every descendant: `li.querySelectorAll('*')` filtered
  on `scrollWidth > clientWidth + 1 && clientWidth > 0`.
- **One stat row is reserved in every tile.** `.services-list` sizes each grid row to its tallest
  tile, so a row of sparse tiles would shrink. The `min-height` of `3.25rem` on
  `.service-container` is one row. Raise it if a widget grows past two stats.
- **Wrapped blocks must not grow.** The file sets `flex: 0 0 calc(50% - 0.5rem)`. With a flex-grow
  of 1, an odd count would stretch the last block across the row.

Some tiles take their blocks from somewhere other than `fields:`:

- **Home Assistant, Pi-hole, qBittorrent, Lidarr, Radarr and Sonarr** are `prometheusmetric` widgets
  with one query per block, so prune by deleting a `metrics:` entry.
- **Headlamp**'s blocks come from `mappings:`, paired by position with the PromQL operands in
  `defaults/main.yml`. Edit both files together.
- **Karma** has two `customapi` widgets under `widgets:`, one per severity, because a widget makes
  one request.
- **Karakeep** is a `customapi` widget that counts the entries of one page of
  `/api/v1/bookmarks?archived=false`, because Karakeep's own widget has no unarchived count. A page
  holds at most 100, so the tile reads 100 for any higher count.

## What each widget reads

- **Headlamp reads Prometheus, not Headlamp.** Headlamp has no service API of its own, and its
  NetworkPolicy blocks the ClusterIP on purpose. The tile's `customapi` widget calls
  `prometheus.<observability-ns>:9090` with the query `homepage_k8s_headlamp_cluster_query`. A
  widget-proxy error on this tile means `prometheus_callers` has lost `homepage`.
- **Karma counts what Karma shows.** Its widgets POST to Karma's `/alerts.json` and show
  `totalAlerts` for critical and warning. It reads Karma and not Prometheus because the Loki ruler's
  alerts reach Alertmanager and never Prometheus. Karma's API ignores the config's
  `filters.default`, so each request repeats that list. A filter added to Karma's defaults goes into
  the tile's requests in the same change. ENFORCED by
  `tests/services/homepage/test_homepage_karma_tile.py::test_each_tile_request_sends_karmas_default_filters`.
- **Pi-hole sums both Pi-holes.** Each counts only the lookups it answered, so each query sums
  `pihole-exporter`'s series over both. The counts cover Pi-hole's own 24-hour window. The tile is
  blank while Prometheus is down.
- **The Home Assistant tile reads Prometheus, not Home Assistant.** Prometheus scrapes both
  bedroom sensors, so the tile holds no Home Assistant token. The tile is blank while Prometheus
  is down.
- **Lidarr, Radarr and Sonarr show exportarr's counts.** *Wanted* is the `_missing_total` series:
  monitored, available and not on disk. `radarr_movie_wanted_total` counts something else. A
  `_queue_total` series exists only while the queue holds an item, so *Queued* ends in
  `or vector(0)`.
- **qBittorrent shows qui's counts.** *Leech* counts the torrents that are downloading, so a paused
  one is left out. *Down* is the rate over the last minute, which is four scrapes. The tile is blank
  while qui is down.
- **These four tiles are up to about a minute late, and blank while Prometheus is down.**
- **The Longhorn widget reads through the Longhorn UI's LAN name.** It GETs
  `https://longhorn.local.<domain>/v1/nodes`, and
  `k8s/roles/longhorn-ui/builder.py:nodes_read_route` admits that one method and path from a pod
  with no sign-in. The UI's nginx proxies it to the manager. Any other path on that name asks for a
  sign-in, so an upstream widget that reads a second path renders an error.
- **The calendar's events come from the internal `ical-proxy`**, all four feeds. It serves its
  last good copy when a fetch from upstream fails.
- **Status dots are off.** `docker.yaml.j2` renders empty and `services.yaml.j2` has no matching
  `server:` or `container:` keys, so tiles render without a dot.

Grafana, CrowdSec and Healthchecks have no widget, each because of the credential it needs: Grafana
a service-account token, CrowdSec a machine credential that can write decisions, and Healthchecks a
project API key made in its UI. Traefik serves no `/api` (the
`DECIDED:` marker in `k8s/roles/traefik/templates/config/traefik.yml.j2`).

**A Jellyfin widget needs `version: 2`.** Jellyfin has a link tile and no widget. The widget's
default version 1 mappings use Emby's path prefix, which this Jellyfin answers with 404.
`version: 2` uses `Sessions` and `Items/Counts`, with the key in an `Authorization` header. A new
`Services` tile is more than an edit to `services.yaml.j2`: the group holds twelve tiles over three
columns, and the calendar column's `repeat(8, …)` encodes those four rows. A thirteenth tile means
working both out again and measuring in the browser.

## `custom.js` refreshes every widget each 5 minutes, because three tiles have no timer

In Homepage v2.11.0 a widget fetches on a timer only when its `component.jsx` passes a
`refreshInterval`. The Karakeep, Karma, Home Assistant and calendar widgets pass one, and so does
each tile that reads Prometheus. The `FreshRSS`, UPS and Speedtest tiles and the weather do not, and
no config key adds one. They fetch again only when SWR, Homepage's data library, hears `focus` on
`window` or `visibilitychange` on `document`.

`custom.js.j2` therefore fires a `focus` event every 5 minutes. SWR skips the refetch while the tab
is hidden, and it does not need the window to hold focus. Three parts depend on each other:

- **`reloadOnReturn` ignores an event whose `isTrusted` is false.** It listens for the same
  `focus`, so it would otherwise reload the page at every refresh.
- **The event is `focus`, never `visibilitychange`.** The LAN probe runs on `visibilitychange`, and
  every link is public until the probe answers.
- **The weather widget's `cache:` stays below the refresh interval.** The cache starts when the
  server's fetch ends, just after the page's timer starts. At 5 minutes, every second refresh would
  read the cache and the weather would be up to 10 minutes old.

The same event refetches `/api/hash`, so an open tab reloads after a Homepage restart and loses any
text in the search box. The operator accepted that on 2026-12-23.
`tests/services/homepage/test_homepage_refreshes_widgets.py` holds the interval and the event.

## A tab reading `Homepage` means the page rendered with no settings

The tab title comes from `title:` in `templates/config/settings.yaml.j2`. `src/pages/index.jsx`
renders `initialSettings.title || "Homepage"`, so a tab that reads `Homepage` means the page
rendered with no settings at all. The `-m ui` smoke test pins the configured title for this reason.

**The server renders `/` on every request, so a fresh pod needs no startup hook.**
`src/pages/index.jsx` at v2.11.0 exports `getServerSideProps`, the image holds no built `en.html`,
and `/` answers `Cache-Control: no-store`. On 2026-12-23 the pinned image ran in a throwaway sandbox
with the rendered config and no hook. Its first load of `/` had the configured title and all 28
tiles.

## How a change reaches the cluster

- **Flux applies it.** The role's `containers_list` entry is in `k8s/services.yml`, and a merged
  change reaches the cluster when `promote` publishes and verifies the next bundle. An image-bump PR
  therefore gets no `land-wait` and no `probe.py health` run. The Kustomization `dependsOn` authelia
  and traefik, and its `wait` holds the rollout.
- **`k8s_autodeploy` gates no apply.** It only decides whether Renovate automerges the image bump.
- **Flux prunes the cluster-scoped RBAC.** Its inventory holds the ClusterRole and
  ClusterRoleBinding, so dropping one from `k8s/roles/homepage/builder.py` deletes it live at the
  next promotion. Deleting the Kustomization deletes them too.
- **The widget credentials come from `homelab-cluster-vars`.** Each is a `${<key>}` placeholder in
  the published render, and Flux substitutes the values. The Kustomization depends on
  `cluster-vars`, so a rotated value is live before homepage reconciles. The renderer stamps a
  restart checksum on the Deployment, so a changed value or config rolls the pod.
  `docs/deploy/secret-rotation.md`, *Rotating a value the cluster reads*, has the steps.

## Why it works this way

- **2026-09-09.** A change to three columns cut off the fourth stat on Karakeep's tile with no
  error, because four stats sat in one row that did not wrap. The descendant check above exists
  because a check on the `<li>` passed.
- **2026-09-09.** A Jellyfin key in a widget URL reached the log while Jellyfin was crash-looping,
  and the operator rotated it. Nine link tiles were added that day and removed at the operator's
  request.
- **2026-09-10.** A broad `:has(#my-calendar)` selector gave the Services list the calendar's eight
  tracks and a 980px column.
