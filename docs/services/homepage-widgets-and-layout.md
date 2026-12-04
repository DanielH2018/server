# homepage widgets and layout — the CSS derivations and the per-widget record

Working-out moved off `k8s/roles/homepage/CLAUDE.md` (#2995), which a session reads on
every touch of the dashboard. The role doc keeps the editing rules; this page keeps the grid and
stat-block derivations, the browser measurements behind them, and the per-widget record of what
is on the dashboard and why.

## The Top Row grid

The two `Top Row` columns are separate grids, so nothing aligns them on its own, and a `calc()`
pin on the calendar broke every time a tile title wrapped at a narrower width. The wrapper
gethomepage puts between a group and its list carries Tailwind's `block!`, so it can never be a
flex container and the list can never be a flex item — that is why ten attempts at a flex or
grid chain all failed.

`custom.css.j2` instead makes the group a flex column, lets the wrapper grow as a block, then
gives the list `height: calc(100% - 0.75rem)` and splits it into eight equal `minmax(0, 1fr)`
tracks with the same `0.75rem` gap the Services grid uses. The calendar spans five tracks, and
each of the three bookmark rows below it takes one. With track `t = (r - g) / 2`, a bookmark
row is half a Services row less half a gap. Nothing is a pixel constant, so it holds for
wrapped titles and every width. A Services group that renders a different row count needs
twice that many tracks, and the calendar spans all but one track per bookmark row.

Every bookmark under the calendar carries `contain: size`, as the calendar does. The tracks are
`1fr`, so the column's intrinsic height makes every track as tall as its tallest tile. Without
the containment, a tile whose name wrapped to two lines at 1280px made each track 64px, and the
column ended 124px below the Services widgets.

The Calendar group is five columns wide, and its fifteen bookmarks fill three rows, every one
drawn icon-only:

1. Gmail, YouTube, Reddit, Twitter, Jellyfin.
1. GitHub, AniList, TFT Assistant, Grafana, Longhorn.
1. n8n, code-server, Deploy, Artifacts, Docs.

Each name and description is hidden in CSS and stays in `services.yaml.j2`, because homepage's
`quicklaunch` search reads both. Deploy, Artifacts and Docs carry an `id:` starting
`calendar-tool-`, and `tests/services/homepage/test_homepage_tool_tile_favicons.py` holds each
one's icon colour against its UI's favicon.

`Top Row` is ITSELF a `div.services-group` wrapping the two column groups, so a
`:has(#my-calendar)` selector matches the outer group too and reaches the Services list — which
shipped Services eight 112px tracks and a 980px column on 2026-09-10. The selectors are scoped
with `:has(> div > ul > #my-calendar)` and `:has(> #my-calendar)` for that reason, and
`#my-calendar` carries `contain: size` so its natural height cannot outgrow the Services column
and set the row height.

### The calendar list item is sized by its grid tracks, never left at `auto`

The card carries `height: 100%`, which resolves only against a definite `<li>` height. A
stretched grid item is definite; an `align-self: start` one computes to `auto`, so the card took
its content height and a `max-height` on the `<li>` clamped only the `<li>`. An `<li>` does not
clip, so the overflow painted over the first row of links; measured at 1280px, a 360px `<li>`
holding a 460px card. `minmax(0, 1fr)` tracks keep a long event list from growing the `<li>` the
other way. `document.elementFromPoint` cannot see this — the links' stretched anchors win the
hit test — so compare `card.getBoundingClientRect().bottom` against the `<li>`'s.

### A bookmark group cannot be laid out inside `Top Row`, at any depth

Nested under `Calendar:` and as a sibling of Services and Calendar were both tried and both
silently ignored: gethomepage v1.13.2 drops the group out of `Top Row` and renders it LAST at
full width, exactly as an unlaid-out group does (#1488, #1490). Nothing logs it and every
repo-side check stays green. The personal links therefore live in the `Calendar` group of
`services.yaml.j2` as SERVICE tiles, `bookmarks.yaml.j2` is an empty list, and there is no
`Bookmarks:` layout entry. `#my-calendar { grid-column: 1 / -1 }` spans the calendar across the
whole group.

## A group's `columns:` is derived from its tile count

A count the columns do not divide leaves an orphan on the last row and a hole beside it, and in
`Top Row` it also makes the Services column overshoot the Calendar beside it — nine tiles at two
columns ran 600px against a 372px Calendar, so 228px sat dead under the Calendar and 424x120
beside Home Assistant. Three columns divides nine exactly and lands at 396px. When you add or
remove a tile in a laid-out group, re-check that the count still divides, and measure in the
browser rather than reasoning about it: `getBoundingClientRect` on the `ul.services-list` gives
the column height.

The groups split by WIDGET, not by topic. A widget-carrying tile is several lines tall and a
link-only tile is one line, so a group holding both leaves ragged holes. `Services` holds every
widget-carrying tile bar the calendar; the link-only ones sit under the calendar in the
`Calendar` group. On 2026-11-28 the `Admin & Tools` group's four tiles moved under the calendar as its
third tile row, and the group was removed.

### An icon-only tile stretches its name anchor, rather than hiding it

gethomepage renders a tile's name inside its own `<a>` carrying the same `href` as the icon
anchor. `display: none` on that anchor leaves only the 48x32 icon as a hit target inside a 165px
tile — most of the tile looks like a button and does nothing. `custom.css.j2` instead covers the
card with that anchor (`position: absolute; inset: 0`, the card is already `relative`) and hides
only the name TEXT. Verify with `document.elementFromPoint` at a tile's centre and its four
edges, not by eye.

## Stat blocks

**A clipped widget is invisible to a check on the tile's `<li>`.** gethomepage lays a widget's
stat blocks out as a non-wrapping flex row inside a card carrying Tailwind's `overflow-clip`, so
a row wider than the card is cut off on the right with no console error, no pod log and a
still-rendering tile. The clipping happens on the `div.service-card` INSIDE the `<li>`, so the
`<li>`'s own `scrollWidth` equals its `clientWidth` and reads clean — that is exactly how the
three-column change shipped having cut 63px off the Karakeep tile's fourth stat. Test every
descendant: `li.querySelectorAll('*')` filtered on `scrollWidth > clientWidth + 1 &&
clientWidth > 0`. `custom.css.j2` wraps those blocks two per row, which also equalises tile
height — every widget carries two to four stats, so all of them occupy two stat rows.

**Stat blocks are laid out by COUNT.** One spans the full width, two or four wrap two to a row,
and three span the full width. Two and four divide evenly at a 50% basis; one and three do not,
so `custom.css.j2` gives those their own basis via `:has(> :first-child:last-child)` and
`:has(> :nth-child(3):last-child)` — an only child, and a third child that is also the last. A widget whose stat count changes moves between these automatically; nothing needs
updating by hand. No widget holds three stats; every one holds one or two.

**Reserve a stat row or a whole grid row shrinks.** `.services-list` sizes each grid row to its
tallest member, so a row whose tiles all hold fewer stat rows than the rows below it drops on its
own — uniform across, visibly different down. `min-height` on `.service-container` makes the
tallest case the only case. It was two rows (`6.5rem`) while widgets carried up to four stats;
the 2026-09-10 pruning capped every widget at two, which fit one row, so it is one row
(`3.25rem`). Raise it again if a widget grows past two stats.

**Wrapped stat blocks must not grow.** `custom.css.j2` sets `flex: 0 0 calc(50% - 0.5rem)`, and
the leading `0` is load-bearing. With `flex-grow: 1` an odd stat count stretches the last block
across the full row, so a three-stat widget renders 128px, 128px, 264px against a uniform 128px
on a four-stat one — same tile height, visibly different blocks. Growth off, an odd count leaves
its last half-row empty and every block matches.

### Which stats a widget can render

The valid `fields:` names for a widget type are the `label="<type>.<name>"` list in
`src/widgets/<type>/component.jsx` upstream — not the labels the tile displays, which are
translations. Every widget here was pruned to at most two stats on 2026-09-10 at the operator's
request, and two of the requested stats do not exist: the Karakeep widget has no *unarchived*
count (`bookmarks` and `archived` are the two numbers it subtracts from, and no widget type here
can express arithmetic), and the `peanut` widget names its two `battery_charge` and `ups_status`.

Three tiles take a different shape. The Home Assistant widget has no `fields:` at all — its
`custom:` entries ARE the blocks, so pruning it means deleting entries. The Headlamp tile's
blocks come from `mappings:` paired positionally to the PromQL operands in `defaults/main.yml`,
so pruning it means editing both files together. The Karma tile carries two `customapi`
widgets under `widgets:`, one per severity, because each widget makes one request. Each POSTs
to Karma's `/alerts.json` and shows its `totalAlerts` under its own `label:`, so its headings
need no CSS rename. It reads Karma rather than Prometheus because the Loki ruler's alerts reach
Alertmanager and never Prometheus. Karma's API ignores the config's `filters.default`, so each
request sends that list itself, and
`tests/services/homepage/test_homepage_karma_tile.py::test_each_tile_request_sends_karmas_default_filters`
holds the two equal.

The `::after` rename in `custom.css.j2` uses `font-size: 0` rather than `visibility: hidden`,
because the box must be sized by the NEW text: "Battery Charge" wrapped to two lines in an 85px
block and took its whole grid row from 120px to 136px.

## The per-widget record

- **The Headlamp tile's widget reads Prometheus, not Headlamp.** Headlamp exposes no service API
  — its backend only proxies the Kubernetes API — and dialling its ClusterIP is fenced off on
  purpose (`k8s/roles/headlamp/templates/networkpolicy.yaml.j2`, re-asserted every deploy by that
  role's policy-probe Job). So the tile shows cluster-state counts from a `customapi` widget
  against `prometheus.<observability-ns>:9090`, with the PromQL in `defaults/main.yml` as
  `homepage_k8s_headlamp_cluster_query`. That call is cross-namespace, so `prometheus-callers`
  (`k8s/roles/netpol-baseline/templates/networkpolicy-prometheus.yaml.j2`) names `homepage` — a
  widget-proxy error on that tile is the symptom of it being dropped.
- **The Longhorn widget dials `longhorn-frontend`, not `longhorn-backend`.** Longhorn's own
  chart-owned `longhorn-manager` policy admits six same-namespace components and nothing else,
  and editing it means editing an object the Longhorn deploy would revert. `longhorn-frontend`
  proxies `/v1` through as `app: longhorn-ui`, which that policy does admit. The UI pods have a
  fence of their own, `k8s/roles/longhorn/templates/networkpolicy-ui.yaml.j2`, which admits
  `app: homepage` beside Traefik. A widget that fails with `ECONNREFUSED` on the frontend
  ClusterIP means that peer is gone. The node-local-manager trap does not apply here: the caller is a pod and the target
  is the frontend Service.
- **Three widgets are deliberately absent**, each blocked on a credential rather than on
  plumbing: Grafana (#1384 — needs a service-account token; only the admin password exists),
  CrowdSec (#1385 — a LAPI machine credential is read/write on decisions) and Healthchecks
  (#1386 — needs a project API key created in the UI). Read the issue before adding one; each
  records why it was not simply plumbed in. Traefik was a fourth (#1383 — `api.insecure: false`
  and the `DECIDED:` marker in `k8s/roles/traefik/templates/dashboard-ingressroute.yaml.j2` mean
  `/api` is served nowhere the widget can reach); its tile was replaced by the deploy queue on
  2026-09-10, so it has no tile to add a widget to.
- **A re-added Jellyfin tile needs `version: 2`.** The tile was dropped on 2026-09-10 and stays
  dropped; this is what to do if it comes back. The widget's default v1 mappings carry Emby's
  path prefix, which this Jellyfin 404s, and which is what erred on every refresh in #1457.
  `version: 2` in the widget block selects the `SessionsV2`/`CountV2` mappings instead:
  `Sessions` and `Items/Counts`, with the key sent as an `Authorization` header and nothing
  credential-shaped in the URL. Restoring the tile is more than a `services.yaml.j2` edit — the
  `Services` group is pinned at twelve tiles over three columns, and the calendar column's
  `grid-template-rows: repeat(8, …)` in `custom.css.j2` encodes that FOUR-row count (two tracks
  per Services row), so a thirteenth tile means re-deriving both and re-measuring in the browser.
- The `docker.yaml` status dots have no k8s equivalent, so `docker.yaml.j2` renders empty and
  `services.yaml.j2` drops the matching `server:`/`container:` keys — tiles render without a dot
  rather than erroring on a `my-docker` host that does not exist here.
- The calendar's own data comes from the internal `ical-proxy`.

## The page fits the side monitor with no scroll

The operator keeps the dashboard on a side monitor whose browser window measures 1536x779 CSS
pixels at a 1.25 device pixel ratio and an 18px root font (measured 2026-12-02). Every height
on the page is in `rem`, so the 18px root makes the page 1.125x taller than a default-font
browser at the same width. At that size the page measured 1044px tall before this layout.
Three changes bring it to 702px:

- **Twelve Services tiles in four rows.** The Scrutiny, slskd and Navidrome tiles were removed
  at the operator's request, and the `scrutiny` and `slskd` entries dropped `homepage_widget`.
- **No group headings.** `custom.css.j2` hides the `Services` and `Calendar` collapse
  buttons, 32px each.
- **The footer is a fixed corner badge.** In the flow it took 120px. Fixed at the bottom
  right, it sits below the last tile row and keeps its version, update notice and refresh
  button.

The calendar shows one week: the row of the month grid that holds the selected day. The month
view draws its 42 days in one wrapping flex row with no element per week, so `custom.css.j2`
carries one rule per possible week. Each rule matches when the selected day falls in that week
and hides the other 35 days. The selected day is the only button without
`calendar-day-hover`. A month with no selected day, reached by the arrows, keeps its first
week.

To check a change against the monitor, size a `homelab-ui` page to 1536x779, add
`html { font-size: 18px }`, and compare `#inner_wrapper`'s `scrollHeight` against its
`clientHeight`. The page itself never scrolls: `#inner_wrapper` does.

## A tab reading `Homepage` means the page rendered with no settings

The browser tab title comes from `title:` in `templates/config/settings.yaml.j2`, and `Homepage`
is the app's default when it has none. The `<title>` fallback in gethomepage's
`src/pages/index.jsx` at v1.13.2 renders `initialSettings.title || "Homepage"`, and
`getStaticProps` returns `initialSettings: {}` when it renders with no settings — so a tab
reading `Homepage` says the page rendered with NO settings, not that the setting was dropped.
The `-m ui` smoke test pins the configured title for exactly this reason; issue #1399 misread a
`Homepage` failure as a stale expectation.

That is the symptom of the baked page the image ships (#1414, settled 2026-09-06 against the
pinned digest). `getStaticProps` carries no `revalidate` key, so `next build` bakes `/` into the
image against the build's own skeleton config, whose `settings.yaml` is empty. In the image:
`/app/.next/server/pages/en.json` reads `"initialSettings":{}`, `en.html` reads `<title
data-next-head="">Homepage</title>`, and `prerender-manifest.json` records
`"initialRevalidateSeconds": false` — nothing expires it. Upstream re-renders only when a
browser's stored `/api/hash` value MISMATCHES the pod's (`src/pages/index.jsx`), and a browser
with no stored value stores it and triggers nothing. A fresh pod visited only by fresh browsers
therefore served the page without settings for the container's whole life, at 1/1 and with
`probe.py health homepage` exiting 0. The `lifecycle.postStart` hook in
`templates/deployment.yaml.j2` calls `/api/revalidate` once at startup, which regenerates `/`
from the config the pod can read. The catch branch of `getStaticProps` is a DIFFERENT failure
and logs `<index>`; the baked page came from the success path and logs nothing, so a pod-log gate
cannot see this one.

## Incident record behind the config-edit rules

The rules in `k8s/roles/homepage/CLAUDE.md` state what to do. This section keeps the incidents that produced four of them.

- **`ingress: false` in `mode: cluster`.** The pod logged an RBAC denial on every page load for its whole life, until #1428 and #1459 found the cause. The denials buried the widget errors that matter.
- **A widget credential in `key:`, not `url:`.** `jellyfin_api_key` leaked through a query string during the 2026-09-09 Jellyfin crash loop (#1499), and the operator rotated it on 2026-09-10.
- **The Longhorn widget URL lives in `settings.yaml.j2`.** PR #1391 shipped a `url:` beside the display options in `widgets.yaml.j2`, and the tile rendered empty with the Deployment at 1/1.
- **The tile list is curated.** On 2026-09-09 nine link tiles were added, and the operator had them removed again the same day. They are routed and reachable, and the operator does not want them on the dashboard.
