# `hosts/components/builder` — the host-package builder and its apt repository (daniel-box)

The builder builds the host packages from master, signs them, and serves the apt repository
the hosts' updater reads. daniel-box's package ships it. The `failure-alert` component ships the
page that a failed run opens. This file holds the rules and the design for the component, and
`docs/deploy/host-packages.md` holds its runbook.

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
nothing new publishes either. The way out is `docs/deploy/host-packages.md`, *When the builder's own package is broken*: put daniel-box
back on the previous version with `homelab-updater.timer` masked, or build one package by hand.

The component reads two values other roles own. `ci_required_contexts` and `ci_ancestor_walk_max`
come from `estate/vars.yml`. The Prometheus ClusterIP in `builder_prom_urls`
repeats `observability_prometheus_cluster_ip`, and
`hosts/lib/tests/package_builder/test_builder_component.py::test_the_settings_carry_the_shared_ci_contexts_and_the_prometheus_cluster_ip`
holds the two equal.

## The builder's run

`hosts/lib/host_package_builder.py` owns the run, and its docstrings have the reasons. Each run:

1. Fetches master into its own bare clone. A failed fetch exits 0 and writes nothing: the fetch
   timestamp then ages, which the fetch-age rule pages on.
1. Chooses the newest commit on the first-parent chain since the last built one whose CI is green.
   The verdict reads every page of the commit's check runs, and a read short of the listing's
   `total_count` grades `pending`. The anchor is master plus a green CI verdict, and nothing more
   (`hosts/lib/host_package_builder.py:DECIDED: the anchor is a commit`, ADR-0021).
1. Renders every host package there with `uv run --frozen` on the tree's own pinned interpreter
   (`hosts/lib/builder_python.py:tree_python`).
1. Checks the rendered keyring against `archive-key.fpr`.
1. Builds each package whose render changed with nfpm, all at one version,
   `0.<first-parent count>+g<12-hex sha>`, and writes `staged/chosen` and the `.deb` files. A
   staged set the signer has not taken yet is rebuilt at the new commit.
1. Records the run in `state.json`, and keeps each render in `published/` for the next comparison.

Every run past the fetch writes `homelab_builder.prom`. The `reason` label of
`homelab_builder_unbuilt_since_timestamp_seconds` is one of `ok`, `hold`, `ancestry`,
`keyring`, `ci`, `no-green`, `token`, `build`, `tools` and `canary`. ADR-0021 records the closed
list. A failing run exits 1 once per reason and tip,
then 0 on a repeat, so `OnFailure=` pages once for each condition. A refusal that came from an
exception writes one stderr line to the journal. The journal keeps that line
only because both units set `SyslogLevel=notice` (ENFORCED:
`hosts/lib/tests/package_builder/test_builder_component.py::test_both_units_keep_a_state_directory_at_0711_and_log_at_notice`).

## The `homelab-tools` step

`hosts/lib/homelab_tool_fetch.py:install_tools` owns the step, and CI's `host_packages_build` job
calls the same function through `host_packages.py fetch-tools`. The render of
`hosts/packages/homelab-tools/` holds pins and no binaries. The builder downloads every pinned file,
checks its digest and runs nfpm over the result. A digest mismatch builds and stages nothing and
writes `reason="tools"`
(`hosts/lib/tests/package_builder/test_host_package_builder_tools.py::test_a_binary_whose_digest_differs_from_its_pin_builds_nothing_and_reads_tools`).

## The rollout gate

daniel-server is the only canary. A run whose changed set holds daniel-server's package and
another host's (`hosts/<host>/`) stages daniel-server's alone and defers the rest. Once the gate
closes, the next run stages every deferred package together. A run that leaves daniel-server's
package unchanged opens no gate. The Pi and daniel-box are in `NEVER_CANARY`: the Pi gets no work
daniel-box or daniel-server could do, and daniel-box runs this builder (`# DECIDED:` at
`CANARY_ORDER`). The shared packages under `packages/` never wait.

While a gate is open the builder builds no other host package, and the unbuilt-since series reads
`reason="canary"` with the gate's commit as `sha` and the canary as `host`. Prometheus's
HostPackageBuilderStalled fires for a gate that stays open past the 7200 s limit every reason
shares.

`hosts/lib/builder_rollout_gate.py` owns the close. The gate closes when the canary reports the
gate's commit or a descendant as applied, with reconcile at 1, or when the operator's root-owned
`/etc/homelab-builder/release` names such a commit. `docs/deploy/host-packages.md` has the
override's runbook step.

## The signer and the publish

`hosts/lib/homelab_repo_sign.py` owns both, and runs as `homelab-signer` in
`homelab-repo-sign.service`. It has no timer: the builder unit's `OnSuccess=` starts it after every
builder run that exits 0, a held run included. The builder unit also carries
`After=homelab-repo-sign.service`, so a builder start never rewrites `staged/` under a running
signer.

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
  1.
- **The publish.** `apt-ftparchive` writes the `amd64` and `arm64` indexes and a
  `Release` whose `Valid-Until` is seven days after its `Date`, and gpg signs it with the key whose
  fingerprint `archive-key.fpr` names. One rename of a symlink points `repo/dists` at the new suite.
- **The index cache.** A damaged cache never reaches the index
  (`hosts/lib/tests/package_builder/test_repo_signer.py::test_a_damaged_cache_never_reaches_the_index`),
  and a run that fails with the cache indexes without it
  (`hosts/lib/tests/package_builder/test_repo_signer.py::test_a_cached_run_that_fails_falls_back_to_an_uncached_one`).
- **The daily re-sign.** With nothing staged, the signer re-signs the unchanged tree once the
  published `Release`'s `Date` is 24 hours old, or once `archive-key.fpr` names another key.
- **The hold.** With `/etc/homelab-builder/hold` present, the builder builds nothing and the
  signer leaves `staged/` as it is. The re-sign still runs, so a long hold does not let
  `Valid-Until` lapse on every host.
- **The sandbox.** The directives that
  `hosts/lib/tests/package_builder/test_builder_component.py::test_each_unit_carries_the_plans_sandbox`
  holds, plus `PrivateNetwork=yes`, writing only `/var/lib/homelab-signer` and `staged/`.

A failure other than a refusal exits 1 once per reason, then 0 on a repeat, so
`OnFailure=homelab-alert@homelab-repo-sign.service` pages once. A refusal pages once per refused set.
A failure keeps `staged/`, and the next successful builder run starts the signer again.
`docs/deploy/host-packages.md` has each page's clear.
