# `hosts/components/builder` — the host-package builder and its apt repository (daniel-box)

The builder builds the host packages from master, signs them, and serves the apt repository
the hosts' updater reads. daniel-box's package ships it. The `failure-alert` component ships the
page that a failed run opens. This file holds the rules and the design for the component, and
`docs/deploy/host-packages.md` holds its runbook.

## What the component installs

`component.yml` and the files beside it declare everything the builder needs:

- The system users `homelab-builder` (uid 902) and `homelab-signer` (uid 903), nologin, each with
  the gid of its uid. The ids sit in the homelab band 900-949, below the ids Ubuntu hands out
  from 999 down, and the users arm holds them fixed.
- `tmpfiles.d/homelab-builder.conf`, which keeps the directories the units' `StateDirectory=` lines do
  not create: `src/` and `uv-cache/` (0700), `staged/` (owned by the builder, group
  `homelab-signer`, 2770, because the builder writes it and the signer empties it), the signer's
  `gnupg/` (0700) and `repo/` (0755), and `/etc/homelab-builder/`. The builder's first
  `ExecStartPre=+` line runs `systemd-tmpfiles --create` on it. Both units set
  `StateDirectoryMode=0711`: the signer traverses the builder's directory to reach `staged/`, as
  `http.server` traverses the signer's to reach `repo/`.
- `/usr/lib/homelab/builder/`, root-owned: `host_package_builder.py`, `homelab_tool_fetch.py` (the
  `homelab-tools` step below), `builder_rollout_gate.py`, `builder_python.py`,
  `homelab_repo_sign.py` and `builder.conf`. The sources are in `hosts/lib/`. The scripts import
  `host_lib.py`, `ci_verdict.py`, `builder_ci_grade.py`, `prom_envelope.py` and `github_rest.py`
  from `/usr/lib/homelab/`, which the `host-lib` component installs. The builder's directory sits outside the builder's `ReadWritePaths`, so a builder run cannot
  rewrite the code the next run executes. `builder.conf` holds the CI contexts the builder grades a
  commit on, its walk bound, the repo and the Prometheus URLs, and no secret.
- `/usr/lib/homelab/publish-textfile` and `/usr/lib/homelab/builder-fingerprint`, both root-owned.
- `homelab-builder.service` and `homelab-builder.timer` (every minute),
  `homelab-repo-sign.service` and `homelab-apt-repo.service`. The package's own enable links live under `/usr/lib/systemd/system`.
- Three ufw rules, one each for the `server_ip` of daniel-server, daniel-pi0 and daniel-pi5, on port
  8791. They admit the three peer hosts and every pod on daniel-server and daniel-pi5, because
  flannel masquerades a pod's traffic to an address outside the pod CIDR to that node's LAN IP. That reach is accepted: the repository serves only signed, public
  packages, and nothing at L3 tells the host apart from its pods.

**The builder's token is a credential.** The unit's `LoadCredential=` line puts it in the
unit's credentials directory as `github_token`, and `homelab-secrets` writes the source file from the secret
`homelab_builder_github_token`. The builder reads that file ahead of
`builder.conf`. A missing credential refuses the run with `reason="token"`.

**The fingerprint file is written on every run.** The builder cannot read the signer's 0700 GnuPG
home, so `builder-fingerprint` runs as root from an `ExecStartPre=+` line, reads the key as
`homelab-signer`, and writes `/etc/homelab-builder/archive-key.fpr` at 0644. A
home with no signing key removes the file and exits 0, so the builder then refuses with
`reason="keyring"`. A home with two keys fails the run. A restored key therefore regenerates the file
on the builder's next run.

**The three tools come from packages.** nfpm and uv are pinned in `hosts/packages/homelab-tools/`,
and CI's `host_packages_build` job reads the same nfpm pin.

**The builder runs on the host's `/usr/bin/python3`, as the signer does.** A run needs no download
before it can report a fault. The builder, the `hosts/lib/` modules it imports and `gh_quota.py`
are stdlib-only and stay loadable on Python 3.14, the floor the package's `python3 (>= 3.14)`
dependency names
(`hosts/lib/tests/package_builder/test_builder_component.py::test_the_builders_modules_import_on_the_hosts_python_without_the_uv_environment`).

**The render runs on the built tree's interpreter, not the builder's.**
`hosts/lib/builder_python.py:tree_python` reads `host_python_version` from the chosen commit's
`estate/vars.yml`, and `render_python` installs it under `UV_PYTHON_INSTALL_DIR`. `render()` passes
it to `uv run --python`. A tree with no pin, a pin that is not a dotted version, or an install that
fails reads `reason="build"`. A pin carried by the builder's unit would ship in
`homelab-daniel-box`, which only this render builds, so a render on it would wait on the package
that carries the pin.

**The package does not generate the signing key.**
`docs/recovery/break-glass.md` item 9 holds the restore, and the rebuild procedure that generates a fresh key.

**A broken builder package.** The builder builds `homelab-daniel-box`, which carries the builder.
When a new version fails to build, the builder publishes nothing, the host keeps the installed
version, and the failure pages once. When a new version builds and installs but breaks the builder,
nothing new publishes either. The way out is `docs/recovery/break-glass.md` item 9: put daniel-box
back on the previous version with `homelab-updater.timer` masked, or build one package by hand.

The component reads two values other roles own. `ci_required_contexts` and `ci_ancestor_walk_max`
come from `estate/vars.yml`. The Prometheus ClusterIP in `builder_prom_urls`
repeats `observability_prometheus_cluster_ip`, and
`hosts/lib/tests/package_builder/test_builder_component.py::test_the_settings_carry_the_shared_ci_contexts_and_the_prometheus_cluster_ip`
holds the two equal.

## The builder's run

Each run fetches master into its own bare clone, chooses the newest commit on the first-parent
chain since the last built one whose CI is green, renders every host package there with `uv
run --frozen`, checks the rendered keyring against `archive-key.fpr`, and builds each package
whose render changed with nfpm. It writes `staged/chosen` and the `.deb` files, all at one
version, `0.<first-parent count>+g<12-hex sha>`. A staged set the signer has not taken yet is
rebuilt at the new commit, because the signer refuses a `staged/` whose versions name two
commits.

`state.json`'s `staged` names the packages whose `.deb` may still be unsigned. `stage()` saves
it before it empties `staged/` or copies a render into `published/`, so a run that fails or is
killed in between leaves the next run a record that matches the disk. `published/` keeps each
render as a copy that preserves symlinks, and the comparison reads a symlink's target text. A
link that dangles inside its own render, such as the Pi package's
`timers.target.wants/homelab-updater.timer`, therefore copies and compares like any other file
The signer's own refusals are a separate path: a refused set moves to
`refused/`, and the signer's alert pages it.

The verdict reads every page of the commit's check runs, because a failing re-run on page 2
would otherwise grade a red commit green. A read short of the listing's `total_count` grades
`pending`, which is never cached.

The anchor is master plus a green CI verdict, and nothing more. The `# DECIDED:` marker in the
script cites ADR-0021:
`hosts/lib/host_package_builder.py:DECIDED: the anchor is a commit`.

Every run past the fetch writes `homelab_builder.prom`, and the unit's `ExecStopPost=-+` line
copies it into the textfile directory. The `reason` label of
`homelab_builder_unbuilt_since_timestamp_seconds` is one of `ok`, `hold`, `ancestry`,
`keyring`, `ci`, `no-green`, `token`, `build`, `tools` and `canary`. `token` is a missing token, or a 401 or
403 from the check-runs read, which the anonymous fetch cannot see. `build` is a render or
nfpm failure at the chosen commit. ADR-0021 records the closed list. `tools` is a
`homelab-tools` pin that could not be fetched or whose sha256 differs from the pin (below). A worktree cleanup
that fails after a refusal is logged, and the run keeps the refusal's reason. A failing run exits 1 once per reason and tip,
then 0 on a repeat, so `OnFailure=` pages once for each condition. A refusal that came from an
exception writes one stderr line, which systemd puts in the journal: the reason, the exception's type
and message, its cause and the call chain that raised it. The journal keeps that line
only because both units set `SyslogLevel=notice`: host-tuning's journald drop-in stores notice
and above, and a unit's output defaults to info. ENFORCED:
`hosts/lib/tests/package_builder/test_builder_component.py::test_both_units_keep_a_state_directory_at_0711_and_log_at_notice`.
A failed fetch exits 0 and writes nothing: the fetch timestamp then ages, which the fetch-age rule pages on.

## The `homelab-tools` step

The render of `hosts/packages/homelab-tools/` holds pins and no binaries: one tree per
architecture, each with an `nfpm.yaml` and a `tools.json`. The `arm64` tree pins only the tools
the spec's `tools_on` lists, which are the ones daniel-pi0's packages name. For each such tree the builder
copies it into `work/`, downloads every pinned file into `tools-cache/<sha256>`, checks the
digest, places each binary under the copy's `root/usr/lib/homelab/bin/`, and runs nfpm there.
A tool that ships as a `.tar.gz` names the file to install, and only that member is read.
The builder fetches and verifies every pin of every changed tree before the first nfpm run,
and before it empties `staged/`, so a digest mismatch builds and stages nothing and writes
`reason="tools"`. A 5xx, a timeout or a connection error is retried until
`hosts/lib/homelab_tool_fetch.py:TOOL_RETRY_WINDOW_S` has passed since the pin's first request,
because an outage of github.com's release host would otherwise fail the run. A pin that outlasts
the window costs that run about six minutes, and at most 8.5 when every request hangs. Any other
HTTP status and a digest mismatch fail at once.
A cached file is hashed again on every use. After a build, the cache keeps
only the digests the render pins. `out/` and `published/` never hold the binaries, so
publish-on-change compares the pins.

The code is `hosts/lib/homelab_tool_fetch.py:install_tools`.
CI's `host_packages_build` job calls the same function through `host_packages.py fetch-tools`.
`hosts/lib/tests/package_builder/test_host_package_builder_tools.py::test_a_binary_whose_digest_differs_from_its_pin_builds_nothing_and_reads_tools`
holds the refusal.

## The rollout gate

daniel-server is the only canary. A run whose changed set holds daniel-server's package and
another host's (`hosts/<host>/`) stages daniel-server's alone and defers the rest. Once the gate
closes, the next run stages every deferred package together. A run that leaves daniel-server's
package unchanged opens no gate. The Pi and daniel-box are in `NEVER_CANARY`: the Pi gets no work
daniel-box or daniel-server could do, and daniel-box runs this builder (`# DECIDED:` at
`CANARY_ORDER`).

While a gate is open the series also carries `host`, the canary's host. monitor-bridge pages a
gate that stays open past the 7200 s floor every reason shares. The shared packages under `packages/` never wait. The run records the gate
`{host, sha}` and the deferred directories in `state.json`, and moves the gate to each newer
canary version it stages. While the gate is open the builder builds no other host package, and
the unbuilt-since series reads `reason="canary"` with the gate's commit as `sha`. A hold or a
failure keeps its own reason.

The gate closes at the start of a run, after the hold check. A gate whose host is not in
`CANARY_ORDER` closes at once. Otherwise it closes in one
of two ways. The operator's
root-owned `/etc/homelab-builder/release` can name the gate's commit or a descendant, and then
Prometheus is not asked. Otherwise the builder reads `homelab_host_applied_info` and
`homelab_host_reconcile_ok` for the canary from the settings file's `PROMETHEUS_URLS`, which
holds the pinned ClusterIP alone. The ClusterIP answers from either node, whichever one runs
Prometheus, so a loopback entry would add nothing. The gate closes when the applied
SHA equals or descends from the gate's commit with reconcile at 1. Any other answer, an
unreadable file or an unreachable Prometheus leaves the gate open. An answer that is not an
instant vector, such as `"data": null`, also leaves it open:
`hosts/lib/builder_rollout_gate.py:parse_vector` raises a `PromAnswerError` that the builder
logs with the address. The builder also logs a `release` file that exists and that it cannot
read. The `z` line in the component's tmpfiles.d file sets an existing one to 0644 before every
run. When Prometheus answers and
the gate stays open, the builder logs the SHA and the `reconcile_ok` the canary reports beside
the gate's commit. After the gate closes, a run
that finds no green commit above the last built one rebuilds the deferred packages at the last
built commit. A pending or red commit on master therefore does not hold them back.

`PROMETHEUS_URLS` renders from `builder_prom_urls` in `component.yml`. The component cannot read
the observability role's `observability_prometheus_cluster_ip`, so the default repeats the address,
and `hosts/lib/tests/package_builder/test_builder_component.py::test_the_settings_carry_the_shared_ci_contexts_and_the_prometheus_cluster_ip`
holds the two equal. The code is
`hosts/lib/builder_rollout_gate.py`, and `docs/deploy/host-packages.md`
has the override's runbook step.

## The signer and the publish

`homelab-repo-sign.service` runs `hosts/lib/homelab_repo_sign.py` as `homelab-signer`. It has no
timer: the builder unit's `OnSuccess=` starts it after every builder run that exits 0, a held
run included. The builder unit also carries `After=homelab-repo-sign.service`, so a builder
start waits for a signer still running and never rewrites `staged/` under it.

The signer's own `OnSuccess=` starts `homelab-updater-poll.service`, so daniel-box checks for the
package it just published without waiting for the poll's timer
(`hosts/lib/tests/package_builder/test_builder_component.py::test_every_successful_builder_run_starts_the_signer_and_waits_for_a_running_one`).
The poll does nothing when no published version is newer (`hosts/components/updater-poll/`).

- **The refusal rule.** The signer reads every `staged/` entry without following a symlink,
  and checks all of them before it copies anything. It accepts `chosen`, holding a 12-hex SHA,
  and `.deb` files whose `Package` starts with `homelab-` and whose `Version` ends in `+g` and
  that SHA, in the builder's `0.<count>+g<sha>` form exactly. One package may appear once per
  architecture (`homelab-tools` stages an `amd64` and an `arm64` build), and twice for one
  architecture is a refusal. Anything else is a refusal: the signer copies the set into
  a `refused/<UTC time>/` directory under the signer's state directory, empties `staged/`, publishes nothing and exits
  1. It names each pool file from the package's control fields, never from the builder's file
  name. A copy, never a rename, because `staged/` and the signer's directory are separate
  `ReadWritePaths=` bind mounts.
- **The publish.** `apt-ftparchive` writes the `amd64` and `arm64` `Packages` indexes and a
  `Release` whose `Valid-Until` is seven days after its `Date`. gpg signs `InRelease` and
  `Release.gpg` with the key whose fingerprint `archive-key.fpr` names. The suite is built in a
  fresh directory under `repo/.snapshots/`, and one rename of a symlink points `repo/dists` at
  it. Every published file is 0644 and every directory 0755, because
  `homelab-apt-repo.service` is a `DynamicUser` that reads through the other bits.
- **The index cache.** `apt-ftparchive` keeps each pool file's index row in
  `/var/lib/homelab-signer/index-cache.db`, so a publish reads only the packages it adds. Only
  the signer writes the file, and `homelab-apt-repo.service` does not serve it. The tool does not
  detect a damaged cache, so the signer records the file's SHA-256 in `state.json` and deletes a
  cache that does not match
  (`hosts/lib/tests/package_builder/test_repo_signer.py::test_a_damaged_cache_never_reaches_the_index`).
  When a run with the cache fails, the signer deletes the cache and indexes without it
  (`hosts/lib/tests/package_builder/test_repo_signer.py::test_a_cached_run_that_fails_falls_back_to_an_uncached_one`).
  A run without a cache reads the whole pool.
- **The daily re-sign.** With nothing staged, the signer re-signs the unchanged tree once the
  published `Release`'s `Date` is 24 hours old, or once `archive-key.fpr` names a key other
  than the one that signed it.
- **The hold.** With `/etc/homelab-builder/hold` present, the builder builds nothing and the
  signer leaves `staged/` as it is. The re-sign still runs, so a long hold does not let
  `Valid-Until` lapse on every host.
- **The metric.** `homelab_repo.prom` carries `homelab_repo_published_info{package,sha,version}
  1` for the newest published version of each package, read from the published indexes. The
  unit's `ExecStopPost=-+` line copies it through `publish-textfile`.
- **The interpreter.** The unit runs the host's `/usr/bin/python3`, because the signer cannot
  read the interpreters uv installs under the builder's 0700 state directory. The script is
  stdlib-only. The signer takes its `log` and its atomic write from `/usr/lib/homelab/host_lib.py`,
  so that file is stdlib-only too. Each host package depends on
  `python3 (>= 3.14)`, the floor both files keep.
- **The sandbox.** The directives that
  `hosts/lib/tests/package_builder/test_builder_component.py::test_each_unit_carries_the_plans_sandbox`
  holds, plus `PrivateNetwork=yes`, writing only `/var/lib/homelab-signer` and `staged/`.

The signer opens `staged/` once with `O_DIRECTORY|O_NOFOLLOW` and reaches every entry through
that descriptor, because the builder owns the directory `staged/` sits in. A `staged/` that is
not a plain directory fails the run with reason `staged` and touches nothing.

A failure other than a refusal exits 1 once per reason (`key`, `index`, `sign`, `staged`, or
`io` for a filesystem or tool error), then 0 on a repeat, so
`OnFailure=homelab-alert@homelab-repo-sign.service` pages once. Run as a script, such a failure
runs once more after a minute, and only a second failure exits 1. A refusal pages once per refused set.
A failure keeps `staged/`, and the next successful builder run starts the signer again. A
publish that fails before its index goes live removes the pool files it added. Once the
`dists` swap has happened, the live index lists those files, so a later failure keeps them.
`docs/deploy/host-packages.md` has each page's clear.

## Autonomous-role contract (the builder and the signer publish host packages with no human in the loop)

Every minute, `homelab-builder.timer` may build the host packages from a master commit and
replace the contents of `staged/` (`hosts/lib/tests/package_builder/test_builder_component.py::test_the_timer_fires_every_minute_and_is_enabled`,
`hosts/lib/tests/package_builder/test_host_package_builder.py::test_an_unconsumed_staged_set_is_replaced_at_the_new_commit`). After each such run,
`homelab-repo-sign.service` may sign and publish what was staged
(`hosts/lib/tests/package_builder/test_builder_component.py::test_every_successful_builder_run_starts_the_signer_and_waits_for_a_running_one`), so every host's updater installs it at its next fire.

- **Scope / exclusions:** the builder writes `/var/lib/homelab-builder/` and its own GitHub
  spend ledger file under `/var/lib/gh-quota`, which its unit's `ReadWritePaths=` enforces
  (`hosts/lib/tests/package_builder/test_builder_component.py::test_each_unit_carries_the_plans_sandbox`), plus
  its metric through `publish-textfile`. It **never**
  signs, publishes or touches `/var/lib/homelab-signer/`, and never builds a commit off
  master's first-parent chain (`hosts/lib/tests/package_builder/test_host_package_builder.py::test_a_green_second_parent_is_never_chosen`) or one
  whose CI is not green (`hosts/lib/tests/package_builder/test_host_package_builder.py::test_a_pending_or_red_tip_over_a_green_parent_builds_the_parent`).
  The signer writes `/var/lib/homelab-signer/` and empties `staged/`, with no network
  (`hosts/lib/tests/package_builder/test_builder_component.py::test_a_signer_with_a_network_or_a_second_writable_path_is_flagged`). It **never**
  publishes a package outside the refusal rule, and never runs code from the builder's clone.
- **Mode (explicit + reversible):** the timer's enable link arms the builder
  (`hosts/lib/tests/package_builder/test_builder_component.py::test_the_timer_fires_every_minute_and_is_enabled`). The hold
  below stops publishing for any length of time (**operator-only**). Never mask the timer for
  that: only the builder starts the signer, and an index nobody re-signs expires after 7 days.
  Dropping the link from a package version stops the timer on the install that drops it.
- **Authoritative sources:** `origin/master` as fetched this run, GitHub's check-runs API
  graded over `CI_CONTEXTS`
  (`hosts/lib/tests/package_builder/test_builder_component.py::test_the_settings_carry_the_shared_ci_contexts_and_the_prometheus_cluster_ip`), and `archive-key.fpr`. The builder reads nothing from its clone
  to decide what to trust. The signer trusts only `staged/chosen` and the control fields of
  the packages it checks, and signs with the key `archive-key.fpr` names.
- **Abort valves:** an empty `CI_CONTEXTS` or a walk bound that is not a positive integer
  (`ci`, `hosts/lib/tests/package_builder/test_host_package_builder.py::test_a_disarmed_ci_config_asks_nothing_builds_nothing_and_pages_once`), a tip
  that does not descend from the last built commit (`ancestry`,
  `hosts/lib/tests/package_builder/test_host_package_builder.py::test_a_tip_that_does_not_descend_from_the_last_built_is_refused`), and a keyring
  that differs from `archive-key.fpr` (`keyring`,
  `hosts/lib/tests/package_builder/test_host_package_builder.py::test_a_keyring_refusal_stages_nothing_and_pages_once`). Each builds nothing. An open
  rollout gate (`canary`) builds no host package but the canary's
  (`hosts/lib/tests/package_builder/test_host_package_builder_rollout.py::test_two_changed_host_packages_stage_the_canary_and_the_shared_one`). The signer's
  refusal rule publishes nothing from a set it refuses
  (`hosts/lib/tests/package_builder/test_repo_signer.py::test_a_staged_set_the_rule_refuses_publishes_nothing`). The operator's root-owned
  `/etc/homelab-builder/hold` stops both from publishing anything new
  (`hosts/lib/tests/package_builder/test_host_package_builder.py::test_a_held_builder_fetches_and_builds_nothing`,
  `hosts/lib/tests/package_builder/test_repo_signer.py::test_a_hold_leaves_staged_alone_and_publishes_nothing`).
  The signer still re-signs the published tree during a hold.
- **Required evidence:** `homelab_builder.prom` on every run past the fetch,
  `homelab_repo.prom` on every publish, a refused set kept under
  the signer's `refused/` directory (`hosts/lib/tests/package_builder/test_repo_signer.py::test_a_staged_set_the_rule_refuses_publishes_nothing`),
  and one Discord page per new failure of either unit
  through `OnFailure=` (`hosts/lib/tests/package_builder/test_builder_component.py::test_both_oneshots_page_through_the_shared_alert_template`).
- **Next-run review:** before widening scope, read `journalctl -u homelab-builder -u
  homelab-repo-sign` for the refusals since the last change, and the builder metric's `reason`
  label.
