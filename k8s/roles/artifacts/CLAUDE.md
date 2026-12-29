# artifacts — the Claude Code artifact browser, and the cross-host sync behind it

Serves the HTML/Markdown artifacts Claude Code sessions write to `~/.claude/artifacts/`
(`estate/vars.yml:artifacts_host_dir`), so a report generated in a
terminal session is readable in a browser behind Authelia. The cross-host sync that feeds it is
a timer in daniel-box's host package
(the `sync-artifacts` check in `hosts/components/claude-code/component.yml`), and this file documents
how that sync behaves.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=artifacts` gates the rollout
- **Image:** `ghcr.io/danielh2018/artifact-server` (`artifacts_k8s_image`)
- **Route:** `artifacts.<domain>` · `artifacts.local.<domain>`, Authelia one_factor
- **Claims:** none (no PVC)
<!-- /generated_from -->

- The Deployment is `RollingUpdate` with one replica, so a roll keeps one pod serving. The host
  directories it mounts are the setup plane's (below), so Flux creates none of them.
- **Its rollout.** The Kustomization's `wait` holds the rollout. The restart checksum the
  renderer stamps on the Deployment rolls the pod, so a ConfigMap edit reaches it.

## The server's code lives in dotfiles, and this role pins its image

The same program runs on every workstation as a loopback server and here as the pod, so one
repo owns it: `DanielH2018/dotfiles`, under `home/private_dot_claude/hooks/artifact-server/`.
**A change to what the server does is a dotfiles PR**, never an edit here.

- **How a change reaches the pod.** A dotfiles merge that touches the server publishes
  `0.1.<run number>` (`.github/workflows/artifact-server-image.yml` there). Renovate opens the
  digest bump in this repo. `k8s_autodeploy: false` keeps that PR from automerging, so a person
  reads each bump before it reaches the internet-facing pod.
- **This role supplies configuration only:** the mounts, the node pin, the env values and the
  service list in the `artifacts-server` ConfigMap, mounted at `/config`. Mounting anything at
  `/app` would hide the image's modules.
- **Every request must carry an allowed Host.** The server refuses any `Host` or `Origin` not in
  `artifacts_allowed_origins`, so both probes send `artifacts.local.<domain>`. Traefik passes
  the client's Host through unchanged.
- **The pod dials nothing.** It serves files from its mounts, and the hosts bring every file
  to it. The `artifacts-egress` policy admits DNS alone
  (`tests/k8s/edge/test_app_egress.py::test_an_app_without_the_internet_has_no_address_rule`).
- **The pod never enables a workstation write path.** Trash, bare-path links and the
  repository facet stay off, and every artifact tree mounts read-only
  (`tests/services/apps/test_artifacts_manifests.py::test_the_deployment_keeps_the_pod_read_only_is_clean`).

## The server sends the Content-Security-Policy, so a report carries what it shows

`k8s/roles/artifacts/builder.py:CONTENT_SECURITY_POLICY` is the policy, and the server sends it on
every response
(`tests/services/apps/test_artifacts_manifests.py::test_a_page_loads_and_sends_on_its_own_host_alone`).
A Traefik header would replace the server's own, so the routes set none.

- A page takes scripts, styles, images and fonts from the artifacts host, from inline code or
  from `data:` and `blob:` URIs. It sends requests and forms to the artifacts host alone.
- A report that names a CDN, a remote image or a live API renders without it, and `eval` does
  not run. Embed the image or the data in the file. A link to another site still opens.
- **An agent's report opens in an origin of its own.** `ARTIFACTS_SANDBOXED_HOSTS` names the agent
  user's tree and triage's
  (`tests/services/apps/test_artifacts_manifests.py::test_the_agents_reports_open_in_an_origin_of_their_own`).
  Such a page cannot call the server, so it has no star button and its contents panel marks no
  section as changed. Star it from the index.
- The workstation's loopback server sends no such header, so a page can work there and not
  here.

## Retiring a service adds its name to `artifacts_retired_services`, never drops it from the index

`k8s/roles/artifacts/defaults/main.yml:artifacts_retired_services` exists so an artifact
*about* a retired service stays findable by name — a document reviewing the kopia retirement is
only searchable if `kopia` is still a recognised term.
**Retiring a service should ADD its name there**, not drop it from
`artifacts_platform_services`. That is the opposite of the usual cleanup instinct, which is why
it is called out here.

## A new scheduled generator declares `artifact:origin` itself, not through a filename prefix

Every index entry carries an `origin`: `scheduled` for an artifact a headless run wrote with no
operator in the session, `session` for everything else. The GUI's origin filter reads it, and a
`scheduled` card shows a chip. A generator declares it with
`<meta name="artifact:origin" content="scheduled">`, or `origin: scheduled` in Markdown
frontmatter. An artifact that declares nothing is `session`, unless its filename starts with an
entry in the server's list of scheduled filename prefixes (in dotfiles), which covers the
changelog-watch artifacts written before the field existed. **A new scheduled generator in this
repo declares its origin rather than asking for a prefix there.**

## Where the pod runs, what it serves and which host directories it mounts

- **Public as well as LAN.** The role's `containers_list` entry sets no `public_route`, so
  `scripts/renderer/builders/edge.py:default_ingressroutes` renders both names, each behind the `authelia`
  middleware. A session's link is the only way anyone reaches an artifact, so a LAN-only link
  fails wherever the reader is. A LAN-only route would also hang on login: Authelia picks its
  portal by the request's domain (the `cookies:` list in `k8s/roles/authelia/`), so a LAN-only
  route sends every login through `auth.local.<domain>`. Where that portal is unreachable,
  the page hangs on the redirect while the service serves fine.
- **Host:** pinned to `daniel-box` (`artifacts_k8s_node`), because it bind-mounts that host's own
  artifact tree.
- **Serves:** a generated index plus the files under `artifacts_host_dir`
  (`~/.claude/artifacts`, daniel-box's own) and `artifacts_peer_dir`
  (`~/.claude/artifacts-peer`, everything pulled from peers).
- **The star button counts down to the prune.** The button shows the days left once seven or
  fewer remain, counting from the file's mtime plus `artifacts_retention_days`. Only a tree in
  `artifacts_swept_hosts` counts down: each host's own tree and the agent user's, which the agent's
  `retention-sweep` prunes. No sweep prunes triage's report tree.
- **This role's deploy creates none of the host directories it mounts.** daniel-box's host
  package creates `artifacts_host_dir`, one peer directory per `artifacts_peer_sources` entry
  and `artifacts_stars_dir`, from
  `hosts/components/claude-code/tmpfiles.d/homelab-artifacts.conf.j2`, because a Flux-owned role
  runs no task. Each is a `type: Directory` hostPath, and `systemd-tmpfiles-setup.service`
  creates them at boot, before the pod starts. The claude_code role's `claude_code_artifacts_*`
  copies of those keys must equal this role's, which
  `hosts/lib/tests/host_baselines/test_claude_artifacts_node_timers.py` holds.
- **The agent user's tree is a third source.** `artifacts_agent_dir`
  (`/var/lib/claude/.claude/artifacts`) mounts read-only at `/srv/artifacts/daniel-box-claude`, so the index lists it as the host
  `daniel-box-claude` beside the operator's `daniel-box`. An empty value removes the volume and
  the mount. The hostPath is `type: Directory`, never `DirectoryOrCreate`: a missing directory
  holds the new pod in ContainerCreating while the old one keeps serving, where kubelet would
  create it root-owned in the agent's home. `claude-agent-setup`, which the claude-code host
  component ships, creates the directory (`2750 claude:ubuntu`, default ACL `g:ubuntu:rX`). The pod runs as `puid:pgid`, not root, so
  it reads that tree through the `ubuntu` group grant.
- **Triage's report tree is a fourth source.** `artifacts_triage_dir`
  (`/var/lib/claude-triage-ctl/reports`, set only while `claude_code_triage_enabled` is true)
  mounts read-only at `/srv/artifacts/daniel-box-claude-triage`. The triage controller,
  `claude-triage-ctl`, owns it, so a session as `claude` can neither fake nor redirect a report.
  The claude-code component's triage tmpfiles entry creates it (`2750 claude-triage-ctl:ubuntu`),
  and the pod reads it through the same group. The path equals `report_dir` in
  `hosts/components/claude-code/templates/claude-triage-pins.j2`
  (`hosts/tests/claude_code/test_claude_triage.py::test_the_artifacts_pod_mounts_the_report_tree_the_host_creates`).

## The peer sync runs from daniel-box, and the direction is not arbitrary

daniel-box's host package ships `/usr/lib/homelab/sync-artifacts` and
`homelab-sync-artifacts.timer`, which every 5 minutes
rsync each entry in `artifacts_peer_sources` onto daniel-box, then push the star
list to the peer's `stars_path`. The template is
`hosts/components/claude-code/templates/sync-artifacts.sh.j2`. The pod and the sync read the
same keys in `estate/vars.yml`, so one edit to the peer list reaches both: Flux applies the
mounts, and the next daniel-box package version carries the sync and its directories.

**daniel-box opens every connection.** The reason is written at the task and is worth repeating
because it looks backwards at first glance: the name `daniel-box` does not resolve from
daniel-server (measured), and a peer-side job would need an ssh key inside the cluster.
It is a host cron rather than a sidecar for the same reason — **the ssh credential stays on the
host and never enters a pod.**

Consequences worth knowing before debugging a missing artifact:

- **An artifact written on daniel-server takes up to 5 minutes to appear.** That is the interval,
  not a fault. A session on daniel-box mounts its own tree directly and never waits.
- **The cron runs as `sys_user`, not root**, and only on `artifacts_k8s_node`
  (daniel-box). An `artifacts` deploy neither renders the script nor installs the cron.
- **Every failed run goes to the journal, and a sustained outage adds one more line.** Read it
  with `journalctl -t sync-artifacts` on daniel-box. Every failed run logs there, with the
  consecutive-failure count, and a recovery logs the streak it ended. The run that reaches
  `claude_code_artifacts_sync_alert_after_failures` consecutive failures is the only one that
  writes to stderr. The cron pipes that stderr to the same tag rather than to mail.
  The script's `DECIDED:` comment has why.
- **The ssh transport passes `ClearAllForwardings=yes`.** `ssh` reads `~/.ssh/config` for every
  connection, so a `LocalForward` on the peer's host entry applies to this one too, and a bind
  collision on its local port fails the whole connection. rsync needs no forward, so the sync
  declines all of them.
- **`CheckFailed` and `CheckNotReporting` for check `sync-artifacts` are the monitor.**
  Every run records one verdict for all peers, after the loop, as a `status=` journal line and
  a textfile. A peer at `claude_code_artifacts_sync_alert_after_failures` consecutive failures
  or more makes it `down`, and it stays `down` on every later run until the peer recovers.
  A shorter streak records `up` and names the streak in the report. The textfile's deadline
  lapsing means the timer itself stopped. The script pushes nothing, so it holds no secret.
- **There is deliberately no file-age staleness check.** rsync copies the peer's own mtimes, so
  the newest file's age measures how often sessions on the peer write artifacts, not whether
  the sync works. A successful `rsync --delete` leaves the mirror equal to the peer, so an `up`
  verdict means an old peer artifact really is the newest one the peer has. The script's `DECIDED:`
  comment carries the reasoning.

## Pruning deletes an artifact after 90 days; a generated script must be `chmod +x` or it ages out

Artifacts age out after 90 days without an update, so a doc that keeps being refreshed as work
lands stays put and an abandoned one clears itself. **Executable files are never pruned** — a
generated script is a tool, not a report. If a session writes one here it must be `chmod +x` or
it ages out with the docs.

**Starred artifacts are never pruned either.** The star on a GUI card and the star button on a
served HTML artifact both write `stars.txt` in `artifacts_stars_dir`, the pod's only writable
mount, and each host's prune reads its own copy.
`k8s/roles/artifacts/docs/artifacts-star-list.md` covers how the list reaches each host,
and the window before it does.
