---
name: renovate-prs
description: Work through the repo's open Renovate PRs — triage each by class, finish the half Renovate could not do, then merge and land. Use when asked to go through / review / clear the Renovate or dependency PRs, when one has sat open for days, when a bot PR's group name says `manual — ...`, or when a green Renovate PR turns out to bump only part of a pin (a 404 asset URL, a stale checksum, a version its runtime rejects).
allowed-tools: Bash, Read, Edit, Write, Grep, Glob
---

Renovate opens PRs here that are **deliberately incomplete**. Many package rules carry
`automerge: false` and a group name ending in a parenthetical — `(manual — finish the targetAbi
+ MD5, raise jellyfin with it)`, `(manual — finish any paired digest: asset_pins.py --refresh
getsops/sops)`,
`(manual — append each resolved version to base-pin-history.tsv; lockstep: app + task runners; k8s_autodeploy: false)`.
That parenthetical is a **work order**, not a label. Merging such a PR on green CI ships half a
bump.

The rest is ordinary: triage by class, finish what needs finishing, then land each one through
`land-after-merge`.

A daily timer runs this same skill unattended where it is armed —
`hosts/components/renovate-agent/CLAUDE.md`.

## 0. An update with no PR is still an update

`gh pr list` cannot see an update Renovate detected but never raised. Those sit in the
Dependency Dashboard's **Pending Status Checks** section (issue #3), and they are supposed to
leave it within their `minimumReleaseAge` — 3 days for a digest bump, 7 for a version one
(`hosts/components/renovate-notify/files/pending_logic.py:DIGEST_SOAK_DAYS`, `hosts/components/renovate-notify/files/pending_logic.py:VERSION_SOAK_DAYS`). The
one exception is the nginx alpine digests (`nginx`, `nginxinc/nginx-unprivileged`), which soak
1 day (the `nginx-` rows of `scripts/tests/test_renovate_package_rules.py::test_each_row_resolves_as_the_table_says`): upstream re-pushes those tags about every 3.6 days, and a 3-day soak restarted on each
re-push left an automerge window the daily Renovate run usually missed (#2886). `renovate-notify`
measures those two rows against the 1-day soak (`hosts/components/renovate-notify/files/pending_logic.py:FAST_DIGEST_SOAK_DAYS`), so their stuck
threshold is 8 days, not 10.
A digest with no release timestamp skips the soak entirely (#3368). Only Docker Hub returns a
timestamp, and only for a tag that names a version. So a GHCR or lscr.io digest, or a digest on
`latest`, `alpine` or `jvm-stable`, has none. The k8s digest rule sets
`minimumReleaseAgeBehaviour: timestamp-optional`, so Renovate raises those at once
(the `no-timestamp-` digest rows of `scripts/tests/test_renovate_package_rules.py::test_each_row_resolves_as_the_table_says`). Without it
they sat in Pending Status Checks indefinitely. A version bump on GHCR, lscr.io or gcr.io has
no timestamp either, so the k8s version rule sets the same behaviour for `docker` minor and
patch bumps (#3370,
the `no-timestamp-` version rows of `scripts/tests/test_renovate_package_rules.py::test_each_row_resolves_as_the_table_says`). Such a bump raises on its first run with no soak; a Docker Hub version
bump keeps its 7 days.

**HISTORY —** Measured 2026-09-02, seven had not: grafana/promtail sat there for 111 days against a 7-day
soak, so the homelab ran promtail 3.3.0 that whole time (issue #886).

`renovate-notify` measures each item's continuous dwell in that section and posts a Discord
digest naming any that passes its soak plus a 7-day grace (`hosts/components/renovate-notify/files/pending_logic.py:PENDING_GRACE_DAYS`). To see the section without waiting
for the digest:

```bash
gh issue view 3 --json body -q .body | sed -n '/## Pending Status Checks/,/^## /p'
```

**Do not tick a stuck item's checkbox on issue #3 to clear it.** The tick forces the branch and
the PR, but it does not end the soak. Whatever holds the item in Pending Status Checks also
holds the forced PR at `renovate/stability-days: pending`, so the PR cannot land. On 2026-10-03
the 12 items the digest listed were ticked. Renovate opened #3330 through #3340 and refreshed
#2335, every one of them still pending, and all 11 new PRs were closed unmerged the same day
(#3365).

**Report a stuck item instead.** Name its branch, its dwell and its soak in your summary, and
check it against the no-release-timestamp cause above. What is known: tdarr is re-pushed faster than its 3-day soak, but four
other images target digests 4 to 13 days old that Renovate still reads as pending, so re-push
churn is not the general cause. Renovate runs here as the Mend hosted app, whose run log lives
on developer.mend.io and is not readable from a session.

**Tick a box only to make a held update visible as a PR on purpose.** Treat that PR as one that
waits for its soak: do not land it, and do not tick its rebase box (§5) while
`renovate/stability-days` reads pending.

**Recovery for a PR forced open mid-soak: close it unmerged.** A grouped `k8s images (manual —
…)` or `k8s image {{depName}} (manual — …)` PR is recreated if closed unmerged, so Renovate
raises it again once the update passes its soak.

## 1. Triage

```bash
gh pr list --author app/renovate --state open --limit 50 \
  --json number,title,headRefName,createdAt,mergeStateStatus \
  --template '{{range .}}{{.number}} | {{.title}} | {{.headRefName}} | {{.mergeStateStatus}} | {{.createdAt}}{{"\n"}}{{end}}'
```

**Compare each PR's merge base against `origin/master` before you read any diff.** Renovate
regenerates a PR's body from current data but leaves the branch on the base it was cut from, so
the body describes one bump while the branch writes another. `gh pr diff` renders against that
same stale base, which is why the disagreement survives a careful read of the diff.

```bash
git fetch -q origin master
git rev-parse origin/master
gh pr list --author app/renovate --state open --limit 50 \
  --json number,baseRefOid,title \
  -q '.[] | [.baseRefOid[0:8], "#" + (.number | tostring), .title] | @tsv'
```

Any PR whose `baseRefOid` is not that SHA is triaged as stale: tick its rebase checkbox (§5)
and read the diff only after Renovate has refreshed the branch. Two of six open Renovate PRs
failed this on 2026-09-10, and both were raised within seven minutes of each other, so **the
tell is the age of the merge base, not the age of the PR**:

- #1513 — body table `0.5.0` → `0.5.2`, branch writes `prek==0.5.0` into
  `.github/workflows/ci.yml`, which is what master already held. Merged as-is it lands nothing
  behind a green CI. A tooling pin that silently no-ops has no repo-side guard.
- #1507 — body table `307d606` → `f98bb7c` for `n8nio/n8n`, branch writes a digest resolving
  to 2.37.9 against a live 2.37.10. That downgrade is caught by
  `test_the_ledger_last_entry_is_the_live_pin`, but only after the ledger row is appended.

A `manual —` PR is the exception: a stale base is expected there. Its rule lets Renovate push to
it only in the Monday window, never to rebase on a master move (`rebaseWhen: "conflicted"`,
`updateNotScheduled: false`, #4011). Each push reruns a CI run that stays red until a person
pushes the manual half. So a manual PR can also sit a few releases behind upstream until Monday.
Do not tick its box during triage. A tick forces an update outside the window too. A PR with a half to finish gets its refresh
from §4, whose finisher rebases the branch onto master first. A manual PR with nothing to finish
(an image pin, ansible-core, k3s) still gets §5's tick right before it lands, which costs one
CI run per landing rather than one per master move.

**A PR whose merge would land nothing is failed by CI, not by this step.** #1741 and #1743
automerged on 2026-09-11 ten seconds after opening, so no session triaged them (#1755). Renovate
had reused the previous bump's branch under the next version's title, and master already held
its content. The `hooks` job's scoping step now exits non-zero when the merge-ref diff against
master is empty, which fails the `prek` gate; `test_ci_empty_pr_merge_fails.py` proves it.
That shape defeats the `baseRefOid` tell above — GitHub reports where master stood when the
PR opened, a few commits back, while the branch's real merge base is a day old. When a PR's
title names a version its diff does not write, read the merge base directly. Fetch the PR
branch on its own line. `FETCH_HEAD` names the first ref a fetch wrote, so fetching master and
the branch together makes it master, and the merge base comes back as master's tip:

```bash
git fetch -q origin master
git fetch -q origin "<headRefName>"
git merge-base origin/master FETCH_HEAD
```

A PR the check fails is closed, not rebased: its content is already on master. Ticking the
rebase box on #1742 and #1749 was consumed and moved neither branch. Why Renovate reuses the
leftover branch is the undetermined half of #1755; §8 lists that branch for deletion.

For each PR read the file list and the diff — `gh pr diff <n> --name-only`, then
`gh pr diff <n> | grep -E '^[-+]' | grep -vE '^(\+\+\+|---)'`. The files decide the class:

| Files | Class | Handling |
|---|---|---|
| `uv.lock` | lock file maintenance | merge; nothing to deploy |
| `k8s/roles/*/defaults/main.yml` | k8s image pin | merge, land with the role's tag |
| same, **title or branch** carries `(manual — k8s_autodeploy: false, …)` — the branch slugifies it to `k8s_autodeploy-false`, and for a single-dependency group that can be the only place it lands (#2641). `groupSingleUpdates: true` on every rule carrying the marker puts it in the title of a PR raised since #2646 (the denylist and base-image rules) or #2654 (the per-package rules); a PR raised before that still titles bare | k8s image pin marked `k8s_autodeploy: false` | nothing to finish; merge through `land.sh`, which deploys it from the merge commit — a bare merge leaves it to the drift monitor (#1886). **An interactive session's job only**: the unattended `renovate_agent` leaves this class open and names the `land.sh` command in its digest, because the denial reason is that a failed deploy here (authelia, traefik, crowdsec) is one `probe.py health` cannot see, so a person is the review (#1939). A title whose parenthetical ENDS with `; k8s_autodeploy: false` after its own work order (`crowdsec bouncer plugin`, `meilisearch`, `karakeep time-tagger pip deps`, `n8n`) is a per-package rule on a denied role (#1963): the work order in front of the marker decides the handling — *When to stop and say so* below — and the marker only says who may land it |
| `k8s/vars.yml`, same title | a cross-role image pin (`crowdsec_k8s_image`, read by crowdsec, traefik and authelia) | same as the row above: `promote` re-renders every tag reading the key, and `land.sh` gates the tags the promotion's changed set names |
| `hosts/components/*/defaults/main.yml` | host plane | often `manual —`; check the rule |
| `k8s/roles/*/templates/Dockerfile*.j2` | in-cluster-built image | merge, land, then verify the pod took the rebuild |
| `hosts/components/pi-compose/services/*/compose.yaml.j2` | a Pi Compose image pin | autoheal's and docker-proxy's digest bumps automerge, and the Pi's updater installs the next package. A `pi image wg-easy (manual — …)` or `grafana/alloy (manual — lockstep …)` PR waits for a person: land it through `land.sh`, which waits for the Pi to install the package, then read the running image with `ssh daniel-pi "docker inspect <service> --format '{{.Image}}'"` and compare it with the digest in the service's `compose.yaml.j2`. `docker ps --format '{{.Image}}'` is no substitute, because it prints the tag and the Pi's local `latest` can point at an older image than the running one (#7089) |
| `prek.toml`, `.github/workflows/*` | tooling | merge; CI is the only consumer |
| `.github/workflows/*`, title `CI runner image` | CI runner image | the PR run proves almost nothing about it — sweep the branch first, §3 *A runner-image bump* |
| `.github/workflows/promote.yml`, `prune-artifacts.yml` and `flux-deletion-drill.yml`, title or branch `cosign (manual — …)` | the `COSIGN_VERSION`/`COSIGN_SHA256` pin of the cosign binary that signs the promoted artifact | not CI-only: Flux's source-controller verifies the signatures this release writes, and the PR run signs nothing. Leave it open for a person, as *When to stop and say so* describes; a bump the controller cannot verify stops every promotion (#4767) |
| anything else | read the rule | see below |

**A denied role's image bumps arrive as one batched PR.** `k8s images (manual — …)` holds
every denied role's image bumps from one Monday window, and `k8s base images (manual — …)`
holds their Dockerfile base images. Land each through one `land.sh` run, which gates every
tag the PR changes. If one image in the batch fails its gate, revert the merge. Renovate
raises the batch again in the next Monday window, so hold the failing image out of it first
with a `matchPackageNames` rule carrying `enabled: false`. The edge and DNS images (traefik, authelia, crowdsec, Pi-hole,
unbound) stay one PR each as `k8s image <image> (manual — …)`, because a failure there takes
down every route or LAN DNS.

**Read the title and the branch together**, with `gh pr list --author app/renovate --json
number,title,headRefName`. The parenthetical is the fastest tell, but Renovate keeps the group
name in the title only for a group holding more than one dependency: a single-dependency group is
titled `Update <dep> …` and its group name survives only in the branch slug (#2641). #2620 read
`Update klutchell/unbound Docker tag to v1.26.1` and its branch is what named it a denied role's
pin. A title reading `Update n8n (manual — append
each resolved version to base-pin-history.tsv; lockstep: app + task runners; k8s_autodeploy: false)` names its group,
and the group name is the work order — here, resolve each new digest to its
`org.opencontainers.image.version` label and append a row to
`k8s/roles/n8n/base-pin-history.tsv`, whose header carries the commands. A digest
bump changes no version string, so the diff alone cannot tell an upgrade from a downgrade: PR
#1440 proposed a lockstep downgrade through nine green checks (issue #1493).

**A body naming a package the diff never touches is a triage signal, not a merge blocker.**
#939 opened titled "Update dependency prek to v0.5.0" with prek's release notes attached, but
its diff touched only the Vale binary pin — a second instance of the jellyfin-ani-sync class
below, this time from a group branch Renovate reused across two unrelated deps. Retitle to
match the diff and merge the real content.

## 2. Read the rule that produced the PR

Never guess at what a bot PR left undone — the rule says so, at length:

```bash
jq -r '.packageRules[] | select(.groupName // "" | test("<fragment>")) | .description' renovate.json
```

Every `automerge: false` rule in this repo carries a description explaining **why it cannot
automerge**, which is the same thing as **what you have to finish**. To see the whole landscape:

```bash
jq -r '.packageRules[] | [(.groupName // "-"), "automerge=" + ((.automerge // false) | tostring)] | @tsv' renovate.json
```

Completion criterion for this step: for every open PR you can name either "nothing to finish"
or the specific artifact the rule says Renovate cannot produce.

## 3. Verify what Renovate actually wrote

**A custom regex manager rewrites only what its `matchStrings` capture.** Where a version
appears in a URL more than once — or where a *different* value in the same string is coupled to
it — the rewritten URL is wrong and CI cannot tell, because nothing in the pipeline fetches it.

The 2026-09-02 case: `jellyfin-ani-sync` release assets are named
`<targetAbi>.-.ani-sync_<version>.zip`. Renovate bumped `v4.1` → `v4.4` and `4.1.0.0` →
`4.4.0.0`, leaving `10.11.6.` — a URL that 404s, next to a checksum still belonging to the old
release, for a plugin whose ABI the pinned server then rejects. Three defects, green CI.

So for any PR that changes a download URL or a version used to build one, check out the
bot's branch and fetch every pin it touched:

```bash
uv run python scripts/validate/asset_pins.py --only <pin name>   # `--list` prints the names
```

**A pin declared by a `# renovate:` annotation finishes with one command.** Its PR title reads
`(manual — finish any paired digest: asset_pins.py --refresh <depName>)`. Run that on the bot's
branch: it fetches every pin whose URL renders from the bumped version, hashes the download and
rewrites the digest in `defaults/`, then commit the result. It trusts the first download, so where
upstream publishes its own checksum (SOPS's `checksums.txt`, CoreDNS's `.sha256` sidecar), compare
before merging. `--list` prints each pin's depNames after `<-`. The unattended agent cannot push
the commit, so it hands the PR over in its digest.

It renders the URL from `defaults/` (including `{{ version }}` references), requires a 200,
hashes the download and compares it to the pinned `_sha256`/`_md5`; a failure names which of
the three broke. `--list` needs no network; without `--only` it fetches every pin in the tree,
and `--skip hypervisor_staging_vm_image` leaves out the 600 MB cloud image.

Take the URL and checksum from the **publisher's own manifest** where one exists, not by
editing the string Renovate produced.

**A runner-image bump verifies by a full sweep on the branch, not by reading a release note.**
CI scopes its hooks to the PR's changed files, and a workflow-only diff matches no hook's `files`
regex — so the green run says nothing about the hooks that read what the image preinstalls
(`validate-render-templates` against its systemd-analyze and Node, gitleaks built with its Go). To
sweep the new image before merging, rebase the branch so it carries master's `workflow_dispatch`
trigger, then dispatch CI on it:

```bash
uv run python scripts/dev/renovate_rebase.py <n>            # wait for Renovate to refresh the branch
gh pr view <n> --json headRefName -q .headRefName           # prints the branch name
gh workflow run ci.yml --ref <branch>                        # paste the branch printed above
gh run list --workflow ci.yml --event workflow_dispatch --limit 1
```

The branch is read and pasted in two commands because a command substitution never
auto-approves (`docs/claude/claude-shell-permissions.md`).

A CI-toolchain pin inherits `minimumReleaseAge` from the catch-all rule in `renovate.json`,
because the `{{depName}}` rule sets no age of its own. The first line therefore exits 3 while
the PR soaks.
Stop there: the dispatch needs the refreshed branch, and dispatching the unrefreshed one
sweeps the old image.

The dispatched run takes the full-sweep path in every job, because each one reads a dispatch as a
push. Dispatch the branch and never master: a red dispatch run pins the required context red on
that master SHA, and `hosts/lib/ci_verdict.py` reads the worst outcome of every run sharing the name
(#2366).

## 4. Finish the incomplete ones in a worktree

A half-done bump is a normal code change: worktree, fix, test, PR. Three rules specific to here:

- **Rebase Renovate's commit onto master and build on top of it** rather than opening a
  parallel PR. Fetch the bot's branch, `git rebase origin/master`, add your commit, push to
  your own branch, then `gh pr close <renovate-pr>` naming the superseding PR. Keeping the
  bot's commit preserves the provenance of the version bump.
- **A coupled pin moves with it.** `raise jellyfin with it` means the image bump is part of
  the same PR, because the repo guards the pair (`tests/services/jellyfin/test_anisync_pin_matches_server.py::test_the_plugin_target_abi_does_not_exceed_the_server`). Run
  the guard the rule points at; it is the completion criterion.
- **The unattended run cannot finish a work order.** It runs as its own user with a token
  that cannot push, merge or file an issue, so it opens no superseding PR
  (`hosts/tests/repo_crons/test_renovate_agent_identity.py::test_the_session_holds_only_the_read_token_and_the_controller_the_write_one`). Its prompt has it
  put the work order in the digest instead. An interactive session finishes the work order and
  lands its own superseding PR as usual. Land it before the next Renovate PR for the same pin:
  Renovate cuts that PR from a master still carrying the old pin, and it conflicts.

## 5. A stale merge base needs a rebase before landing

A branch pins what was current when it was cut. Age of the PR is one way that happens and the
smaller one — §1's `baseRefOid` check is the reliable tell, and it fires on a PR raised
minutes ago. Check the digest against the registry before landing it, and where either the
digest or the base has moved, hand the refresh back to Renovate — tick the rebase checkbox in
the PR body:

```bash
uv run python scripts/dev/renovate_rebase.py <n>
```

It is idempotent (a ticked box exits 0 and writes nothing,
`scripts/dev/tests/repo_tools/test_renovate_rebase.py::test_main_is_idempotent_on_a_ticked_box`), exits 1 on a body with no
`<!-- rebase-check -->` box, which is a PR Renovate did not author
(`scripts/dev/tests/repo_tools/test_renovate_rebase.py::test_main_refuses_a_body_with_no_box_without_editing`), and exits 3 on a PR still
inside its soak, naming `renovate/stability-days` and writing nothing
(`scripts/dev/tests/repo_tools/test_renovate_rebase.py::test_main_refuses_to_tick_a_soaking_pr`). Renovate refreshes the
branch within a cycle. Do not hand-edit the digest: the next Renovate
run would rewrite it anyway.

**A PR still inside its `minimumReleaseAge` is not rebased, whatever the box says.** Its
`renovate/stability-days` check reads pending, and Renovate skips updating that branch until
the soak ends. A rebase request is not consent to bypass the soak. Renovate answers the tick
with a "Rebase not applied" comment on the PR and leaves the box ticked. The comment says
Renovate rebases the branch once its update has met those checks. #2335 sat CONFLICTING for 38 hours this way (issue #2368),
and an agent read the stall as a broken rebase. Wait for the soak rather than ticking again.
The branch's `unpend-branch` checkbox on issue #3 does not shorten the soak either: it forces a
PR, and that PR still reads `renovate/stability-days: pending` (§0).

`renovate_rebase.py` now enforces that paragraph rather than relying on you to remember it: it
reads the PR's status rollup, and on a pending `renovate/stability-days` it names the soak and
exits 3 without ticking (#2630,
`scripts/dev/tests/repo_tools/test_renovate_rebase.py::test_main_names_the_soak_on_a_pr_whose_box_is_already_ticked`). It refuses even where the box is unticked, so that exit 0
never reads as "the rebase is coming" while the soak holds it.

A box Renovate left ticked through the soak should still be honoured. Renovate rereads the box
on every run, and its comment promises the rebase once the soak clears. If a run after the soak
leaves the box ticked and the branch unrebased, re-request it:

```bash
uv run python scripts/dev/renovate_rebase.py --retick <n>
```

`--retick` writes the box unticked, then ticked, as two separate edits (#2655,
`scripts/dev/tests/repo_tools/test_renovate_rebase.py::test_retick_unticks_then_reticks_a_spent_box_after_the_soak`). It refuses with
exit 3 unless `renovate/stability-days` reads SUCCESS, so it cannot spend a tick during the
soak (`scripts/dev/tests/repo_tools/test_renovate_rebase.py::test_retick_refuses_a_pr_still_soaking`). If the second edit fails, the box is left unticked; a plain run ticks it
(`scripts/dev/tests/repo_tools/test_renovate_rebase.py::test_retick_names_the_unticked_box_when_the_second_edit_fails`).

## 6. Land them one at a time

Land each PR with the [`land-after-merge` invocation](../land-after-merge/SKILL.md#the-invocation),
run as written there. Its `--arm-merge` merges inside the script
itself, so no session answers the permission prompt a bare `gh pr merge` raises (issue #979).
The unattended daily run lands through `renovate-agent-land@<n>.service` instead, as its
prompt says, because its own token cannot merge
(`hosts/tests/repo_crons/test_renovate_agent_identity.py::test_the_runner_lands_through_the_lander_the_polkit_rule_admits`).

**Serialize.** One landing at a time holds the landing turn, and the others wait for it
(`scripts/deploy_tools/tests/land_merge/test_land_turn.py::test_a_landing_waits_while_another_holds_the_turn`);
the skill's verdict table says what to do with the line each prints.

## 7. Verify the bump, not the rollout

`VERDICT: settled` says the workload is healthy. It cannot say the new version is running.

- **An upstream version bump:** ask the app. `kubectl -n homelab logs deploy/<svc> | grep -i version`,
  or the service's own version endpoint.
- **A built image** (`Dockerfile*.j2`): confirm the pod resolved the digest the registry serves.
  The `built-images-pull-always` row of `tests/k8s/rendered_properties/_workload_property_rows.py` guards
  the usual cause.
- **A plugin or extension:** confirm the host loaded it, not just that the file is on disk.

## 8. Census the branches no PR and no dashboard entry speaks for

A `renovate/*` branch outlives the PR that carried it, and the cause is a ruleset, not
neglect. The "Default" branch ruleset (17358590) applies `deletion` and `non_fast_forward` to
every ref with an admin-only bypass, so GitHub refuses the app's own delete after a merge and
its force-push on a rebase: the rule-suites API (`gh api
repos/DanielH2018/server/rulesets/rule-suites?time_period=week`) logged 26 `renovate[bot]`
refusals in the month to 2026-09-11, retried on every Renovate run. `delete_branch_on_merge`
runs as the merging actor, so a branch the operator merged is deleted and a branch Renovate
merged is not. That survivor is the stale-green automerge of §1 (#1759). The fix is the
`refs/heads/renovate/**` exclusion on that ruleset, which `github-ruleset-drift.sh` alerts on
when missing; once it is in place Renovate deletes these itself and this census should come
back empty. Such a branch reads `diverged` against master and is invisible to every arm of
`renovate-notify` by construction: the notifier reads open PRs and the Dependency Dashboard,
and an orphan branch appears in neither. Nothing else reports it, so census it here.

```bash
uv run python scripts/dev/renovate_branch_sweep.py            # the orphan list, report only
```

The report ends with the exact `--prune` command for the branches it listed.

Both of its readings are deliberately wider than the markers and authors seen on any one day
(#1629). The dashboard match is `[a-z-]+-branch=` rather than the three verbs issue #3 happened
to carry, because Renovate emits other section markers with their own `<verb>-branch=` prefix
and an unmatched one makes every branch in that section read as an orphan. The open-PR list
carries no `--author` filter, because the question is whether ANY open PR speaks for the branch
— §4's pattern of rebasing the bot's commit onto your own branch opens exactly such a PR. Both
errors ran toward over-reporting, so neither ever hid an orphan; the script's docstring carries
the same two decisions at the line.

Twelve branches answered that on 2026-09-10, and nine branches with an empty orphan set answered
it later the same day — the branches were pruned in between, so treat the count as a reading
rather than a baseline. Sort each one into a class before you say anything
about it. `git fetch -q origin` then
`git diff origin/master...origin/<branch> | grep -E '^\+[^+]'` names the file and the value the
branch writes — then read that key's value **on master**, because a three-dot diff renders the
`-` side from the merge base and inherits §1's trap:

1. **Settled.** Master is at, or ahead of, the value the branch writes — merge residue, or a
   bump a later one overtook. Nothing is pending and nothing is lost. Eight of the twelve were
   residue and three more were overtaken, `renovate/prek` writing `prek==0.5.0` against a
   master already on 0.5.2.
2. **A bump for a dependency master no longer has.** `renovate/k8s-image-grafanapromtail` bumps
   `grafana/promtail` in `k8s/roles/loki-homelab/defaults/main.yml`; that file pins
   `grafana/alloy` now, and no k8s role pins promtail at all. The bump has nothing to land on.
3. **A pending update that lost its dashboard entry.** The dependency still exists in the tree
   and master's pin is behind what the branch writes. This is the only class that costs
   anything, and it is §0's failure with the dashboard row gone too — file a finding naming the
   dependency and the version master is stuck on.

**Report the list; never delete a branch.** A branch with no PR is not proof the work on it is
gone, and a sweep is the operator's call. When the operator asks for one,
`renovate_branch_sweep.py --prune <branch> [<branch> ...]` runs `git push origin --delete
<branch>` for each branch you name, and that is the whole of it. Name only the branches you
classified: `--prune` re-runs the census and deletes a named branch only while it is still an
orphan, so a branch that gained a PR or dashboard entry since the report is skipped with a line
saying so (exit 0), and a branch orphaned since the report is never deleted unseen. A bare
`--prune` is a usage error (exit 64). Do not reach for a config
fix instead: Renovate's own `pruneStaleBranches` defaults to true and should already remove an
orphan branch it created, and why it has not here is undetermined — the Mend hosted run log is
not readable from a session, the same limit §0 names. Name the orphan list in the run's
closing summary so the count is visible over time.

## When to stop and say so

- The rule's parenthetical names work you cannot verify — an upgrade plan (`k3s control plane`),
  a DB format migration (`meilisearch`), a WAF component needing a deliberate redeploy
  (`crowdsec bouncer plugin`). Report what the rule asks for and leave the PR open. The
  `; k8s_autodeploy: false` those two also carry does not change this: it is the marker that
  keeps the unattended `renovate_agent` off them (#1963,
  `hosts/components/renovate-agent/tests/test_land_renovate_pr.py::test_each_check_refuses_the_pr_that_breaks_it`),
  not a second work order.
- The new version's release notes name a breaking change. Renovate does not read them; you do.
- A landing hits a genuine hold — `CLAUDE.md` → *When to wait* governs, not this skill.
