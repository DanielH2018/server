# tft-assistant — Teamfight Tactics comp reference, built from crawled ranked matches

One pod with two containers from one image. The crawler stores ranked matches from Riot's API
and builds one static page from them once an hour. The web container serves that page. The
image and its source are [`DanielH2018/tft-assistant`](https://github.com/DanielH2018/tft-assistant).
See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=tft-assistant` gates the rollout
- **Image:** `ghcr.io/danielh2018/tft-assistant` (`tft_assistant_k8s_image`)
- **Route:** `tft.<domain>` · `tft.local.<domain>`, Authelia one_factor
- **Claims:** `tft-assistant-data` (no backup (StorageClass longhorn-nobackup)),
  `tft-assistant-keep` (weekly -> B2 (default target))
<!-- /generated_from -->

## Notable

- **The route must stay behind Authelia.** The crawler runs on a personal Riot API key, and
  Riot's terms forbid public use of an app on one. Do not add a public bypass to the
  `tft-assistant` entry in `k8s/services.yml`.
- **The web container holds no key.** Only the crawler container reads the Secret
  (`k8s/roles/tft-assistant/builder.py:secret`). The web container runs the image's
  `serve` command: the built page, and an API over the notes a reader writes on it. It
  mounts the data volume read-only and writes the kept volume only.
- **The pod reaches the internet and DNS, and no private address**, through the
  `tft-assistant-egress` policy
  (`tests/k8s/edge/test_app_egress.py::test_a_public_address_is_admitted_and_a_private_one_is_not`).
- **The data volume is not backed up, on purpose.** Its storage class is
  `k8s/roles/tft-assistant/defaults/main.yml:tft_assistant_k8s_storage_class`. Every byte
  comes back from Riot's API, Community Dragon and Data Dragon. After a lost volume the pod crawls again,
  and the page has data within its first hour.
- **The kept volume is backed up weekly.** It holds what no API gives back: the notes, and the comp
  ids the notes are keyed by. Its storage class is
  `k8s/roles/tft-assistant/defaults/main.yml:tft_assistant_k8s_keep_storage_class`. The
  crawler writes the comp ids at `/data/keep`, and the web container writes the notes at
  `/state/keep`, which is the same claim.
  `k8s/roles/tft-assistant/builder.py:deployment` says why the two paths differ.
  The operator ruled that weekly to B2 is the cadence and the target for this claim, and
  declined a daily R2 backup.
- **The API checks nobody's identity.** Authelia is the only thing between the route and a
  write to the notes, which is a second reason the route keeps its login.
- **daniel-box's host reaches the Service directly, for `tft dev`.**
  `k8s/roles/netpol-baseline/builder.py:tft_assistant` admits daniel-box's
  flannel.1 address on port 8080, and nothing else. The operator accepted
  its cost: a NetworkPolicy cannot filter by HTTP method, so any process on daniel-box can also
  write the notes. The route still goes through Authelia.
- **A dead key shows as a page that goes stale, and nothing restarts.** A
  failed crawl prints `the crawl failed and the next cycle tries again` in the crawler's log
  and the crawler stays up. The web container keeps serving the last page, whose footer
  states the age of its newest match. Loki's ruler fires `TftAssistantCrawlFailing`
  (`k8s/roles/loki-homelab/files/rules/homelab-logs.yaml`) once two cycles in 3 hours print
  that line. A failed static-data download fires nothing. A personal key does not expire on
  a schedule. A development key expires after 24 hours, so a Secret that holds one needs the
  rotation under *Editing* every day.
- **A static-data outage keeps the last page too.** A failed download from Community Dragon
  or Data Dragon falls back to the cached copy, however old, and the log prints
  `kept the cached <file>: the download failed`. With no copy cached, as on the first build
  after a new Data Dragon version, the log prints
  `the build could not download its static data and the next cycle tries again`, the
  crawler stays up, and the web container keeps serving the last page.
- **The crawler must not exit over a condition that outlasts a restart.** A crawler that
  exits restarts in a loop and the pod reads 1/2. A looping crawler stops the page updating,
  raises an alert and fails a deploy that changes this role.
- **The route reaches the page through the Service's cluster IP.**
  `k8s/roles/tft-assistant/builder.py:DECIDED: the route goes to the Service's cluster IP`
  holds the reason: Traefik skips a pod that is not serving, and kube-proxy does not.
  `tests/k8s/edge/test_unready_services_route_through_the_cluster_ip.py::test_every_route_to_an_unready_publishing_service_uses_its_cluster_ip`
  holds the pair, the Service's field and the route's.
- **The route carries the larger rate limit, `rate-limit-tft-assistant`.** A browser fetches each
  icon once, as it comes near the view, and keeps it for a year. A first visit asks for about 110
  icons, and a quick pass through every tab for about 340 of Set 19's 580. The edge's default
  burst of 150 answered part of that with 429. An icon is named by its content, so a release
  renames the icons only when it changes how they are made. The profile is in
  `k8s/roles/traefik/builder_lib/middlewares.py`, and
  `tests/k8s/edge/test_tft_assistant_rate_limit.py` holds its burst above two readers who each fetch every icon.
- **The page keeps its endpoint while the pod is unready.**
  `k8s/roles/tft-assistant/builder.py:DECIDED: the page keeps its endpoint while the pod is unready`
  holds the reason. The role ships its own Service for that one field.
- **The readiness probe asks `/api/health`, never the page.** The page is several megabytes.
  The kubelet reads 10 KB of an answer and hangs up, and the server logs each broken write.
  A probe of `/index.html` logged 360 tracebacks an hour and fired `WorkloadLogErrors`.
- **The pod is pinned to one node.**
  `k8s/roles/tft-assistant/builder.py:DECIDED: pinned to the node with memory to spare`
  holds the reason, and
  `k8s/roles/tft-assistant/defaults/main.yml:tft_assistant_k8s_node` names the node.
- **A new set needs a release of the image, and a new patch does not.** The image carries
  each set's first patch. The crawler adds each later patch from Riot's published patch
  notes, read at most once in six hours. A patch starts 17.5 hours after its notes, on purpose,
  and the page names it once it has 1,000 boards. A failed read keeps the last copy. The image's repository publishes
  on a version tag, and Renovate offers the bump to the pin in
  `k8s/roles/tft-assistant/defaults/main.yml`, key `tft_assistant_k8s_image`.

## Autonomous-role contract

The crawler changes state with no human in the loop, so its authority is written here to
keep a later edit from widening it.

- **Schedule.** One cycle an hour, started by the process itself. No CronJob runs.
- **Writes, and nothing else.** Files on the role's two volumes: the match store, a cache of
  Community Dragon's and Data Dragon's static data, a copy of TFT Academy's tier list page and the built page on
  the data volume, and the comp ids on
  the kept volume. The built page is a site: the page, its icons, and the files of boards that
  the page's Explorer tab reads. A board file is named by its content, so selections of the same
  matches share one, and each stays for a day after the last build that named it. The crawl never
  writes the notes. It writes nothing in the cluster and has no
  use for the Kubernetes API.
- **Calls out.** Riot's API, on the `americas`, `europe` and `asia` routing hosts and the
  `na1`, `euw1` and `kr` platform hosts, `raw.communitydragon.org`, and
  `ddragon.leagueoflegends.com` for a set Community Dragon does not describe. It stays under the
  key's rate limit of 100 requests per two minutes per routing host. It also
  reads `tftacademy.com`, each page at most once in six hours: the comp tier list, for the
  augments and the advice of each comp's guide, and the tables page with the pages its index
  lists for the game and the traits, for the Tables tab. Set 19 makes that eight pages. It reads the list of game updates on
  `teamfighttactics.leagueoflegends.com` at most once in six hours, for the patches after the
  set's first. A failed read keeps the last copy.
- **Reads.** One Secret key, `RIOT_API_KEY`.

## Seeing a page change before a release

To see a change to the page's files on the live data, edit them in `~/tft-assistant` on
daniel-box and keep `https://tft-dev.local.<domain>` open on the LAN. `homelab-tft-dev.service`
(`hosts/components/tft-dev/`) serves that checkout's `src/tft_assistant/web/` around the
snapshots that the pod serves. The page swaps in a changed `style.css` and reloads for any
other change, within a second. It needs no Riot key, and notes written on it go to a scratch
store. A change to the analysis still needs `tft build`. The app's README, *Work on the page*,
has the rest.

To run a second dev page from another checkout, such as a session's worktree, run `tft dev`
there by hand. It listens on 127.0.0.1:8766 unless `--host` and `--port` say otherwise. Read
the ClusterIP first with `kubectl -n homelab get svc tft-assistant -o jsonpath='{.spec.clusterIP}'`
and pass it literally:

```sh
uv run tft dev --port 8767 --source http://<clusterIP>:8080
```

## Editing

- Manifests: `k8s/roles/tft-assistant/builder.py`. The IngressRoutes come from
  `scripts/renderer/builders/edge.py:default_ingressroutes`, off the `containers_list` entry.
- Image pin, Renovate stance, resources, node, uid and the claim:
  `k8s/roles/tft-assistant/defaults/main.yml`.
- Rotating `riot_api_key` (**operator-only**): `docs/deploy/secret-rotation.md`, *Rotating a
  value the cluster reads*, has the steps.
