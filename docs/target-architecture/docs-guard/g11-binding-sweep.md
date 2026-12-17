# G11 — The binding sweep

Status: DONE. The measure is corrected
([#8699](https://github.com/DanielH2018/server/pull/8699)), and the pilot batch, step 1,
is done ([#8707](https://github.com/DanielH2018/server/pull/8707)). Step 2 is done: eighteen
batches landed on 2026-11-14 and 2026-11-15. Step 3 is done. The pilot's 30-day comparison
is done, and *The 30-day comparison* below has it. *Operator ruling, 2026-12-16* has what it
means for the sweep's citations.

Depends on: [G7](g7-removed-names.md) and [G10](g10-value-rows.md). The sweep reads the
doc set the first defines and binds sentences to the rows the second builds.
[G9](g9-blocking-gate.md) stopped at its measurement on 2026-11-13, so the sweep binds a
description to the advisory notice, not to a gate.

Unblocks: none.

[ADR-0031](../../adr/0031-each-kind-of-fact-has-one-stateless-detector.md) records the
decision this slice serves.

## Goal and exit criterion

G7 and G10 build detectors. This slice gives them something to read. It is a fan-out
over the instruction files: `CLAUDE.md`, rules, skills and agents.

Exit: `fact_status.py report` shows the five root `CLAUDE.md` sections citing content
atoms, and the load-weighted share of sections that cite nothing has fallen in every
batch.

## Baseline at `4d85f67c5`

- 176 of 411 `CLAUDE.md` sections cited nothing, including the five root sections that
  loaded 177 times each in the instruction log's window.
- 136 of 671 citations pinned content. The other 535 were path atoms.

## Design

Each batch classifies every sentence in its sections and moves it to its home:

```diff
+  a value                 → a VALUES row (G10)
+  a behaviour             → a test node with "# fact:"
+  a description of code   → a symbol, YAML or marker citation, which the notice lists
+  history                 → **HISTORY —
   a directive             → stays, cites nothing
 .claude/rules/facts.md   rewritten to the end-state model
 .claude/agents/homelab-docs-freshness-reviewer.md
-  tiers 2 and 3 (churn-ranked guesses)
+  reads the sections `report` ranks as loaded most and cited least
```

Batches run in order of load count, from `report`'s ranking. No ratchet enforces the
count: a ratchet on uncited sections fails restructures and moves. `report` prints the two
shares, and they are the measure.

## Steps, as PRs

1. The root `CLAUDE.md` and `.claude/rules/`, as the pilot batch. Thirty days after it,
   the notice's unedited rows per content citation are compared with the 0.29 that G9
   measured.
2. Roughly 25 batches over the nested `CLAUDE.md` files, skills and agents, through the
   issue fan-out.
3. `.claude/rules/facts.md` and the freshness reviewer's tiers.

## Before the pilot: the measure

`fact_status.py report` ranked a section with no prose as citing nothing. On 2026-11-14
five of its ten most-read rows were of that kind: the root `CLAUDE.md` title, and the
frontmatter that opens four rule files. 14 of the 582 sections in the instruction files
hold no prose: 10 preambles and 4 headings whose text all sits under subheadings.
`scripts/lib/facts/citations.py:has_prose` leaves them out, and the backlog fell from 262
rows to 248. The exit criterion reads this ranking, so the correction comes before the
first batch.

## Step 1 result

The pilot bound the four root `CLAUDE.md` sections that cited nothing. The plan counted
five: the fifth was the file's title, which holds no prose.

| Section | Sentence | Bound to |
|---|---|---|
| After a PR Merges | only `land.sh` reports how a landing ended | the `Verdict` symbol |
| When to wait | `probe.py landing` reads the hold and master CI | the `run_landing` symbol |
| When to wait | a docs-only change ends `nothing-to-deploy` | a test node |
| Parallel Claude Sessions | the `worktree-` branch prefix | the `branch_prefix` symbol |
| Parallel Claude Sessions | the `--sessions` listing | the `print_all_sessions` symbol |
| Pre-commit Hooks | the files the commit-time hooks run | the `hook_files` symbol |
| Pre-commit Hooks | the advice `repo_guards.py` prints | the `ADVICE` symbol |
| Pre-commit Hooks | one untracked file parks the checkout sync | a test node |

- **The one value has no detector.** The section says the hooks run "twenty-five" test
  files. A test held that count against the hooks until the operator ruled on 2026-12-16
  that a test pinning prose guards nothing, and
  [#12200](https://github.com/DanielH2018/server/issues/12200) removed it. The sentence
  stays bound to the `hook_files` symbol, so an edit there names the section in the advice
  `repo_guards.py` prints.
- **Three sentences stay unbound.** "CI's `pytest` job runs the whole suite on every PR"
  has no citable owner: the job's YAML holds action pins Renovate bumps, which the
  `renovate-pin` rule refuses. The Claude Code binary's refusal of a command it cannot
  verify, and the `ExitWorktree` warning, describe the harness, which this tree does not
  hold.
- **Four rule sections are left.** Two are directives and cite nothing by design: "A check
  that reaches over a network measures its transport first" in `python-layout.md`, and
  "Never print a secret value" in `k8s-templates.md`. The two in `docker.md` wait for a
  fan-out batch that was editing that file on 2026-11-14.
- The root file grew by eight citations. The 30-day comparison counts the notice rows they
  draw against the 0.29 unedited rows per content citation that G9 measured.

## Step 2 result

Eighteen batches ran through the issue fan-out, one issue each
([#8744](https://github.com/DanielH2018/server/issues/8744) to
[#8761](https://github.com/DanielH2018/server/issues/8761)), and all eighteen PRs landed.
The plan guessed 25 batches. Each batch costs a CI run and a landing, so the docs were
grouped by role family instead.

| Measure | At `9460c6413`, before | At `9d6c21f21`, after |
|---|---|---|
| Sections with prose that cite nothing | 245 of 571 | 43 of 571 |
| `CLAUDE.md` sections that cite nothing | 168 of 421 | 13 of 421 |
| Citations | 960 | 1,672 |
| Citations that pin content | 178, or 19% | 648, or 39% |

- **The sweep corrected more than 50 false sentences.** Each batch checked a sentence
  against the code before binding it. The corrections range from a retired Ansible unit
  name to docs that named an Intel GPU on a host with an AMD one. Each PR body lists its
  own under *What was false*.
- **The 43 sections left fall into three groups.** Twelve were kept out of the batches:
  two directive rules, `.claude/rules/docker.md`, the issue-fanout skill and the
  freshness reviewer that step 3 rewrites. Three hold only a generated block
  ([#8787](https://github.com/DanielH2018/server/issues/8787)). The other 28 hold only
  directives, or describe something this tree does not hold: an upstream app, the Claude
  Code harness or GitHub.
- **No batch added a `VALUES` row.** Eighteen batches appending to one list would have
  conflicted at merge. Each PR body lists the rows it owes, and
  [#8812](https://github.com/DanielH2018/server/pull/8812) added them.
- **The citation grammar cannot reach three shapes**: a list entry in YAML, a root-level
  file, and an absence. `.claude/rules/facts.md` describes each.
- **The measure is the plain count.** The instruction log rotated during the sweep, so
  the read counts before and after do not compare.

## Step 3 result

`.claude/rules/facts.md` now opens with the end-state model: a table of the six kinds of
sentence, each with its home and its detector, then the three shapes no citation reaches.
The grammar moved under its own heading, *Sections and the citation grammar*, and the
`# fact:` comment on `test_every_cited_test_exists` moved with it. The rewrite also names
every lint rule `fact_status.py lint` can print, since its `fix:` line points here: six of
them had no sentence before. The *Commands* bullet for `report` keeps the generated-block
case and points to `report.py` for the session-byte rows it used to restate.

The freshness reviewer's tiers 2 and 3 are gone. Tier 2 now reads the `backlog` list of
`fact_status.py report --json`, the sections loaded most that cite nothing. A hand-written
`docs/` page is reviewed only when the dispatch names it. The reviewer's four sections that
cited nothing are bound, and its unit paragraph no longer says the tooling grades
`CLAUDE.md` only.

| Measure | Before | After |
|---|---|---|
| Sections with prose that cite nothing | 34 | 30 |
| Citations | 1,697 | 1,714 |
| Citations that pin content | 669 | 677 |

## The 30-day comparison

Measured on 2026-12-16. Neither the pilot nor the sweep left a false sentence in a graded row.

| Measure | G9, 30 days to 2026-11-13 | The pilot, 30 days from #8707 | Every instruction file, 2026-11-15 to 2026-12-14 |
|---|---|---|---|
| Content citations at the window's end | 161 | 8 | 1,231 |
| Moved rows | 98 | 7 | 663 |
| Moved rows whose section the commit left unedited | 48 | 3 | 442 |
| Those rows as pairs of commit and section | 47 | 3 | 404 |
| Pairs per content citation | 0.29 | 0.38 | 0.33 |
| Unedited rows that left a false sentence | 3 of 48, or 6% | 0 of 3 | 0 of 50 graded |

- **The pilot alone decides little.** Eight citations drew three unedited rows, so one row more
  or less moves the rate by 0.125. The wide count is the one to read for the sweep.
- **The rate held while the citations grew.** The instruction files hold 7.6 times the content
  citations that G9 counted, and they drew 8.6 times the pairs.
- **0 of 50 does not show that the share is zero.** A true share of 6%, which is G9's, would
  give no false row in about one sample of 50 in 22.
- **What moved was seldom what the sentence says.** In the 50 rows, 25 changed a function's
  body, 13 a test's internals and 12 a registry entry that the sentence does not name.
- **A gate is ruled out on volume too.** G9's second threshold was fewer than 116 acks in 30
  days. 404 pairs is about 3.5 times that.
- **90 of the 442 unedited rows cite a test node.** Without them the pairs fall from 404 to 328.
  A test that stops holding fails its own run, so those rows repeat a detector that exists.

**How it was measured.** The notice replay is not in `report`, so a scratch script ran its body
from `d494d4084` over the current `scripts/lib/facts/notice.py:moved_sections`, with no change
to the repo. [G9](g9-blocking-gate.md) has the steps that restore it. The script's citation
count gives G9's 161 at `c7723b3e7`. The pilot's window is 2026-11-14T15:59:39Z to
2026-12-14T15:59:39Z. Two of its citations changed path when their test files moved, so they
were matched by test name. Citations the root file gained after #8707 are not counted as the
pilot's.

The script, `notice_replay.py`, ran at `c56326d3b`:

```python
import json
import sys
from datetime import datetime
from pathlib import Path

from lib.facts.notice import Tree, moved_sections
from lib.facts.citations import parse_citations
from lib.facts.replay import first_parent_commits


def content_citations(repo: Path, rev: str) -> dict[str, int]:
    """Content citations per doc at ``rev``, each counted once per section."""
    out: dict[str, int] = {}
    with Tree(repo, rev) as tree:
        for doc in tree.docs():
            n = sum(
                len({c.raw for c in parse_citations(s.body)[0] if c.form != "path"})
                for s in tree.sections(doc) or []
            )
            if n:
                out[doc] = n
    return out


repo = Path(sys.argv[1])
since, until = (datetime.fromisoformat(a) for a in sys.argv[2:4])
commits = first_parent_commits(repo, since, until)
rows, crashed = [], []
for sha, parent in commits:
    if parent is None:
        continue
    try:
        found = moved_sections(repo, parent, sha)
    except Exception as e:
        crashed.append({"commit": sha, "error": repr(e)})
        continue
    rows += [
        {"commit": sha, "unit": r.unit, "atom": r.atom, "form": r.form,
         "kind": r.kind, "prose_edited": r.prose_edited}
        for r in found
    ]
first, last = commits[0][0], commits[-1][0]
json.dump(
    {
        "commits": len(commits), "first": first, "last": last, "crashed": crashed,
        "citations_at_first": content_citations(repo, first),
        "citations_at_last": content_citations(repo, last),
        "rows": rows,
    },
    sys.stdout,
)
```

```sh
uv run python notice_replay.py . 2026-11-14T15:59:40+00:00 2026-12-15T00:00:00+00:00 > notice.json
```

It read 1,743 commits with no crashes. The counts then come from its `rows`, leaving out `path` rows:

- An unedited row has kind `moved` and `prose_edited` false.
- The wide window keeps the commits dated 2026-11-15T00:00Z to 2026-12-15T00:00Z.
- A pilot row's section is in the root `CLAUDE.md`, and its atom ends in one of `Verdict`,
  `run_landing`, `branch_prefix`, `print_all_sessions`, `hook_files`, `ADVICE`,
  `test_the_real_classifier_derives_nothing_from_a_docs_only_path` or
  `test_an_untracked_file_is_refused`. All seven rows are dated
  2026-11-19 to 2026-12-10.

**The sample.** The session fixed the rule before it read a row: the 50 unedited rows with the
lowest SHA-256 of `<commit> <unit> <atom>`, with the full commit hash and single
spaces. It read each section at the commit against the atom's diff. One session graded every
row, and no second grader checked it.

The pilot's three unedited rows:

| Commit | Section | Atom | What moved | Why it still holds |
|---|---|---|---|---|
| [`ee6dd2fa6`](https://github.com/DanielH2018/server/commit/ee6dd2fa6) | *When to wait* | `test_the_real_classifier_derives_nothing_from_a_docs_only_path` | a test's internals | a docs path in the fixture |
| [`5dda825fc`](https://github.com/DanielH2018/server/commit/5dda825fc) | *When to wait* | `landing_blockers.py:run_landing` | a function's signature | type annotations |
| [`cdc024d41`](https://github.com/DanielH2018/server/commit/cdc024d41) | *Parallel Claude Sessions* | `session-health.py:print_all_sessions` | a function's signature | type annotations |

The 50 sampled rows. None left a false sentence, and row 23 is the one that could be argued:

| # | Commit | Section | Atom | What moved | Why it still holds |
|---|---|---|---|---|---|
| 1 | [`fcaadd97b`](https://github.com/DanielH2018/server/commit/fcaadd97b) | `k8s/roles/karakeep/CLAUDE.md`, No screenshots; the pruner only logs until karakeep_k8s_pruner_apply is true | [`deployment`](https://github.com/DanielH2018/server/blob/fcaadd97b/k8s/roles/karakeep/builder.py) | a function's body | added a rate-limiter variable; the screenshot setting stayed |
| 2 | [`4b01e3604`](https://github.com/DanielH2018/server/commit/4b01e3604) | `k8s/roles/blackbox-exporter/CLAUDE.md`, Notable | [`CONFIG_FILE_ROWS`](https://github.com/DanielH2018/server/blob/4b01e3604/tests/repo/_config_file_rows.py) | a registry entry | a test path inside another row moved |
| 3 | [`180dbd748`](https://github.com/DanielH2018/server/commit/180dbd748) | `k8s/roles/monitor-bridge/CLAUDE.md`, Gates and hysteresis | [`CHECKS`](https://github.com/DanielH2018/server/blob/180dbd748/k8s/roles/monitor-bridge/files/check_table.py) | a registry entry | a check was added; no sentence counts them |
| 4 | [`dc4b434d4`](https://github.com/DanielH2018/server/commit/dc4b434d4) | `.claude/agents/homelab-backup-observability-reviewer.md`, Tools (read-only) | [`SUBCOMMANDS`](https://github.com/DanielH2018/server/blob/dc4b434d4/scripts/diagnostics/probe_lib/subcommands.py) | a registry entry | a `unit` subcommand was added; the four named ones stayed |
| 5 | [`cdc024d41`](https://github.com/DanielH2018/server/commit/cdc024d41) | `k8s/roles/bazarr/CLAUDE.md`, Notable | [`netpol_callers`](https://github.com/DanielH2018/server/blob/cdc024d41/scripts/renderer/template_filters/homepage_tiles.py) | a function's body | type annotations |
| 6 | [`c312de71b`](https://github.com/DanielH2018/server/commit/c312de71b) | `k8s/roles/media-volume/CLAUDE.md`, Notable | [`test_a_wrong_link_count_fails_the_job`](https://github.com/DanielH2018/server/blob/c312de71b/k8s/roles/media-volume/tests/test_media_volume_verify.py) | a test's internals | the copy helper changed; the claim is the same |
| 7 | [`fd6099b65`](https://github.com/DanielH2018/server/commit/fd6099b65) | `.claude/agents/homelab-network-diagnostician.md`, Method | [`containers_list`](https://github.com/DanielH2018/server/blob/fd6099b65/k8s/services.yml) | a registry entry | a caller was added to two entries |
| 8 | [`a933ee36b`](https://github.com/DanielH2018/server/commit/a933ee36b) | `.claude/skills/new-k8s-service/SKILL.md`, Adding a k3s service | [`components`](https://github.com/DanielH2018/server/blob/a933ee36b/hosts/daniel-server/package.yml) | a registry entry | a component was added; still no Docker |
| 9 | [`ae68bed26`](https://github.com/DanielH2018/server/commit/ae68bed26) | `.claude/agents/homelab-network-diagnostician.md`, Method | [`containers_list`](https://github.com/DanielH2018/server/blob/ae68bed26/k8s/services.yml) | a registry entry | a metrics port was added to one entry |
| 10 | [`eb043f426`](https://github.com/DanielH2018/server/commit/eb043f426) | `k8s/roles/node-exporter/CLAUDE.md`, The textfile collector directory | [`test_both_not_reporting_rules_carry_the_scripts_deadline`](https://github.com/DanielH2018/server/blob/eb043f426/k8s/roles/node-exporter/tests/test_iscsi_sessions.py) | a test's internals | a typed YAML read |
| 11 | [`8f8198b67`](https://github.com/DanielH2018/server/commit/8f8198b67) | `hosts/components/renovate-notify/CLAUDE.md`, Notification is fingerprint-gated, not state-gated | [`main`](https://github.com/DanielH2018/server/blob/8f8198b67/hosts/components/renovate-notify/files/renovate_notify.py) | a function's body | message composition; state is still written only after delivery |
| 12 | [`170e98dea`](https://github.com/DanielH2018/server/commit/170e98dea) | `k8s/roles/longhorn-reconcile/CLAUDE.md`, At a glance | [`resolved_tier_lists`](https://github.com/DanielH2018/server/blob/170e98dea/scripts/lib/service_tiers.py) | a function's body | reads the namespace through `shared_vars` |
| 13 | [`ee6dd2fa6`](https://github.com/DanielH2018/server/commit/ee6dd2fa6) | `CLAUDE.md`, When to wait | [`test_the_real_classifier_derives_nothing_from_a_docs_only_path`](https://github.com/DanielH2018/server/blob/ee6dd2fa6/scripts/deploy_tools/tests/land/test_land_pipeline.py) | a test's internals | a docs path in the fixture; also a pilot row |
| 14 | [`d449b1e82`](https://github.com/DanielH2018/server/commit/d449b1e82) | `k8s/roles/image-builder/CLAUDE.md`, At a glance | [`render_images`](https://github.com/DanielH2018/server/blob/d449b1e82/scripts/renderer/renderer_lib/images.py) | a function's body | dropped the `host` parameter |
| 15 | [`75b8ca5e1`](https://github.com/DanielH2018/server/commit/75b8ca5e1) | `hosts/components/deploy-ui/CLAUDE.md`, Changes | [`change_rows`](https://github.com/DanielH2018/server/blob/75b8ca5e1/hosts/components/deploy-ui/files/deploy_ui_lib/deploy_ui_changes.py) | a function's body | one parameter became a timestamp; still the one mapping |
| 16 | [`34cfa7845`](https://github.com/DanielH2018/server/commit/34cfa7845) | `k8s/roles/qbittorrent/CLAUDE.md`, qbittorrent — torrent client behind a WireGuard sidecar | [`sidecar`](https://github.com/DanielH2018/server/blob/34cfa7845/scripts/renderer/builders/wireguard.py) | a function's body | the reason string for the writable root |
| 17 | [`d37f8e639`](https://github.com/DanielH2018/server/commit/d37f8e639) | `.claude/skills/ha-edit-automation/SKILL.md`, 3. Carry a NEW config file into the ConfigMap | [`shipped_dir_list_errors`](https://github.com/DanielH2018/server/blob/d37f8e639/scripts/home_assistant/validate_ha_config.py) | a function's body | typed reads; still fails on either mismatch |
| 18 | [`31b8d2547`](https://github.com/DanielH2018/server/commit/31b8d2547) | `k8s/roles/loki-homelab/CLAUDE.md`, A departed pod's logs survive it — an empty result is usually the query | [`_build_parser`](https://github.com/DanielH2018/server/blob/31b8d2547/scripts/diagnostics/probe_lib/cli_parser.py) | a function's body | two other subcommands' parsers moved out |
| 19 | [`4b01e3604`](https://github.com/DanielH2018/server/commit/4b01e3604) | `k8s/roles/jellyfin/CLAUDE.md`, At a glance | [`CONFIG_FILE_ROWS`](https://github.com/DanielH2018/server/blob/4b01e3604/tests/repo/_config_file_rows.py) | a registry entry | a test path inside another row moved |
| 20 | [`c91ff6ecb`](https://github.com/DanielH2018/server/commit/c91ff6ecb) | `k8s/roles/longhorn-reconcile/CLAUDE.md`, longhorn-reconcile — the hourly job that holds each volume in its backup tier | [`test_the_role_grants_nothing_on_deployments`](https://github.com/DanielH2018/server/blob/c91ff6ecb/k8s/roles/longhorn-reconcile/tests/test_longhorn_reconcile_render.py) | a test's internals | reads the rendered file by its new name |
| 21 | [`cb06e7784`](https://github.com/DanielH2018/server/commit/cb06e7784) | `k8s/roles/traefik/CLAUDE.md`, traefik — the cluster ingress edge | [`test_the_derived_traefik_edge_agrees_with_the_render`](https://github.com/DanielH2018/server/blob/cb06e7784/tests/deploy/test_k8s_toposort.py) | a test's internals | an exemption was dropped, so the claim is wider |
| 22 | [`1cccd15f8`](https://github.com/DanielH2018/server/commit/1cccd15f8) | `hosts/components/deploy-ui/CLAUDE.md`, Landing queue | [`test_waiting_landings_rank_by_when_they_queued_then_the_stepped_out_is_clean`](https://github.com/DanielH2018/server/blob/1cccd15f8/hosts/components/deploy-ui/tests/test_deploy_ui_states.py) | a test's internals | rows became typed; same order asserted |
| 23 | [`7a64823b9`](https://github.com/DanielH2018/server/commit/7a64823b9) | `.claude/skills/ha-edit-automation/SKILL.md`, 5. Deploy + confirm it loaded | [`resolution_errors`](https://github.com/DanielH2018/server/blob/7a64823b9/scripts/home_assistant/ha_state_checks.py) | a function's body, arguable | automations also resolve by alias now; the sentence about the snapshot is incomplete, not false |
| 24 | [`170e98dea`](https://github.com/DanielH2018/server/commit/170e98dea) | `k8s/roles/node-exporter/CLAUDE.md`, The textfile collector directory | [`test_the_cgroup_pairs_follow_the_inventory`](https://github.com/DanielH2018/server/blob/170e98dea/tests/services/test_host_check_rule_literals.py) | a test's internals | reads host vars through a helper |
| 25 | [`a933ee36b`](https://github.com/DanielH2018/server/commit/a933ee36b) | `.claude/skills/new-k8s-service/SKILL.md`, Adding a k3s service | [`components`](https://github.com/DanielH2018/server/blob/a933ee36b/hosts/daniel-box/package.yml) | a registry entry | a component was added; still no Docker |
| 26 | [`cbd4d98c4`](https://github.com/DanielH2018/server/commit/cbd4d98c4) | `k8s/roles/qui/CLAUDE.md`, Notable | [`test_the_metrics_listener_container_port_and_service_share_the_scrape_port`](https://github.com/DanielH2018/server/blob/cbd4d98c4/k8s/roles/qui/tests/test_qui_render.py) | a test's internals | renders one role, not all |
| 27 | [`ce5c3abfa`](https://github.com/DanielH2018/server/commit/ce5c3abfa) | `.claude/agents/homelab-network-diagnostician.md`, Method | [`containers_list`](https://github.com/DanielH2018/server/blob/ce5c3abfa/k8s/services.yml) | a registry entry | a caller was added to one entry |
| 28 | [`2a6999e3d`](https://github.com/DanielH2018/server/commit/2a6999e3d) | `hosts/components/renovate-notify/CLAUDE.md`, Verifying a deploy took effect | [`main`](https://github.com/DanielH2018/server/blob/2a6999e3d/hosts/components/renovate-notify/files/renovate_notify.py) | a function's body | another request and one more guard; `last_run` is still written last |
| 29 | [`51652cc3f`](https://github.com/DanielH2018/server/commit/51652cc3f) | `.claude/agents/homelab-network-diagnostician.md`, Method | [`containers_list`](https://github.com/DanielH2018/server/blob/51652cc3f/cluster/services.yml) | a registry entry | a bypass path was added to one entry |
| 30 | [`97ccb8d68`](https://github.com/DanielH2018/server/commit/97ccb8d68) | `CLAUDE.md`, When to wait | [`_bar`](https://github.com/DanielH2018/server/blob/97ccb8d68/scripts/deploy_tools/land_lib/slots.py) | a function's body | a serial PR can yield the turn; what the section says about waiting still holds |
| 31 | [`15656fead`](https://github.com/DanielH2018/server/commit/15656fead) | `k8s/roles/deploy-ui/CLAUDE.md`, The games identity | [`default_ingressroutes`](https://github.com/DanielH2018/server/blob/15656fead/scripts/renderer/builders/edge.py) | a function's body | a new optional parameter |
| 32 | [`fa379c2fa`](https://github.com/DanielH2018/server/commit/fa379c2fa) | `k8s/roles/arr-notification/CLAUDE.md`, The Job form | [`open_url`](https://github.com/DanielH2018/server/blob/fa379c2fa/scripts/renderer/job_files/flux_job_connect.py) | a function's body | a return type and a typed opener |
| 33 | [`eb043f426`](https://github.com/DanielH2018/server/commit/eb043f426) | `k8s/roles/pihole/CLAUDE.md`, The sibling guard and its break-glass | [`test_pihole_waits_on_the_guard_for_longer_than_its_deadline`](https://github.com/DanielH2018/server/blob/eb043f426/k8s/roles/pihole/tests/test_pihole_precheck.py) | a test's internals | a typed YAML read |
| 34 | [`da293a25c`](https://github.com/DanielH2018/server/commit/da293a25c) | `k8s/roles/speedtest/CLAUDE.md`, Notable | [`deployment`](https://github.com/DanielH2018/server/blob/da293a25c/k8s/roles/speedtest/builder.py) | a function's body | the seed container's builder moved; the environment stayed |
| 35 | [`a7a4aac86`](https://github.com/DanielH2018/server/commit/a7a4aac86) | `k8s/roles/deploy-ui/CLAUDE.md`, The games identity | [`default_ingressroutes`](https://github.com/DanielH2018/server/blob/a7a4aac86/scripts/renderer/builders/edge.py) | a function's body | a helper was renamed |
| 36 | [`eb043f426`](https://github.com/DanielH2018/server/commit/eb043f426) | `hosts/components/claude-code/CLAUDE.md`, Autonomous-role contract (claude-triage@, a session started by a monitor episode) | [`test_the_triage_kubeconfig_names_the_api_by_the_hosts_lan_address`](https://github.com/DanielH2018/server/blob/eb043f426/hosts/lib/tests/components/test_t2_egress_component.py) | a test's internals | a typed YAML read |
| 37 | [`d45cd9bf5`](https://github.com/DanielH2018/server/commit/d45cd9bf5) | `k8s/roles/prowlarr/CLAUDE.md`, prowlarr — indexer manager for the arr stack | [`flaresolverr`](https://github.com/DanielH2018/server/blob/d45cd9bf5/k8s/roles/prowlarr/builder.py) | a function's body | a read-only root and its volumes |
| 38 | [`0b7f2098d`](https://github.com/DanielH2018/server/commit/0b7f2098d) | `k8s/roles/image-builder/CLAUDE.md`, Flux-owned roles (target slice D5.4) | [`BUILT_IMAGE_TAG_STUBS`](https://github.com/DanielH2018/server/blob/0b7f2098d/scripts/lib/render_guard.py) | a registry entry | a retired server's stub was dropped |
| 39 | [`8fd42bdc9`](https://github.com/DanielH2018/server/commit/8fd42bdc9) | `CLAUDE.md`, When to wait | [`_bar`](https://github.com/DanielH2018/server/blob/8fd42bdc9/scripts/deploy_tools/land_lib/slots.py) | a function's body | returns a `Bar`, not a tuple |
| 40 | [`c8e5d2493`](https://github.com/DanielH2018/server/commit/c8e5d2493) | `k8s/roles/scrutiny/CLAUDE.md`, scrutiny — SMART disk monitoring | [`web`](https://github.com/DanielH2018/server/blob/c8e5d2493/k8s/roles/scrutiny/builder.py) | a function's body | a read-only root and its volume |
| 41 | [`700e12a39`](https://github.com/DanielH2018/server/commit/700e12a39) | `k8s/roles/loki-homelab/CLAUDE.md`, At a glance | [`with_ha_ban`](https://github.com/DanielH2018/server/blob/700e12a39/k8s/roles/monitor-bridge/files/checks/service.py) | a function's body | a return type |
| 42 | [`c94888bf2`](https://github.com/DanielH2018/server/commit/c94888bf2) | `.claude/agents/homelab-cicd-reviewer.md`, The mental model | [`select`](https://github.com/DanielH2018/server/blob/c94888bf2/scripts/dev/affected_lib/table.py) | a function's body | pathspecs matched through a compiled object |
| 43 | [`2e25606bf`](https://github.com/DanielH2018/server/commit/2e25606bf) | `k8s/roles/flux/CLAUDE.md`, Tokens | [`test_the_live_registry_marks_exactly_the_three_record_keys`](https://github.com/DanielH2018/server/blob/2e25606bf/scripts/secrets_mgmt/tests/test_secret_registry.py) | a test's internals | reads through `load_registry` |
| 44 | [`e648e6110`](https://github.com/DanielH2018/server/commit/e648e6110) | `k8s/roles/valheim/CLAUDE.md`, At a glance | [`ghcr_refs`](https://github.com/DanielH2018/server/blob/e648e6110/scripts/renderer/renderer_lib/images.py) | a function's body | dropped the `owned` parameter; the ref is still rewritten |
| 45 | [`6c27059ce`](https://github.com/DanielH2018/server/commit/6c27059ce) | `k8s/roles/monitor-bridge/CLAUDE.md`, Checks | [`render_secrets`](https://github.com/DanielH2018/server/blob/6c27059ce/k8s/roles/monitor-bridge/defaults/main.yml) | a registry entry | a credential was added; the Secret still holds only credentials |
| 46 | [`8305cbf3e`](https://github.com/DanielH2018/server/commit/8305cbf3e) | `k8s/roles/arr-notification/CLAUDE.md`, k8s/arr-notification — the shared arr Discord Connect declaration | [`main`](https://github.com/DanielH2018/server/blob/8305cbf3e/k8s/roles/arr-notification/files/seed_arr_notification.py) | a function's body | a guard for a missing docstring |
| 47 | [`bbfd03bf1`](https://github.com/DanielH2018/server/commit/bbfd03bf1) | `k8s/roles/media-volume/CLAUDE.md`, Notable | [`test_a_wrong_link_count_fails_the_job`](https://github.com/DanielH2018/server/blob/bbfd03bf1/k8s/roles/media-volume/tests/test_media_volume_verify.py) | a test's internals | a call helper; same assertion |
| 48 | [`df1e78ad0`](https://github.com/DanielH2018/server/commit/df1e78ad0) | `hosts/components/deploy-ui/CLAUDE.md`, In flight | [`test_page_links_pr_numbers_to_github_is_clean`](https://github.com/DanielH2018/server/blob/df1e78ad0/hosts/components/deploy-ui/tests/test_deploy_ui_app.py) | a test's internals | the page's script variable was renamed |
| 49 | [`bf43fee9b`](https://github.com/DanielH2018/server/commit/bf43fee9b) | `.claude/skills/ha-edit-automation/SKILL.md`, 6. Commit | [`decide`](https://github.com/DanielH2018/server/blob/bf43fee9b/scripts/deploy_tools/promote.py) | a function's body | compares with an enum member |
| 50 | [`6f1ccc382`](https://github.com/DanielH2018/server/commit/6f1ccc382) | `hosts/components/renovate-notify/CLAUDE.md`, Verifying a deploy took effect | [`main`](https://github.com/DanielH2018/server/blob/6f1ccc382/hosts/components/renovate-notify/files/renovate_notify.py) | a function's body | parses its arguments; `last_run` is untouched |

## Operator ruling, 2026-12-16

The sweep's citations stay, and the notice stops printing a row for a cited test whose body
changed. The test's own run already fails when the claim stops holding. Over the measured
window this takes the unedited pairs from 404 to 328.

- A cited test that a PR deletes still gives a `gone` row.
  [ADR-0023](../../adr/0023-fact-support-is-a-diff-notice.md) keeps those.
- The notice stays advice, as [G9](g9-blocking-gate.md) left it.
- The counts in *The 30-day comparison* were taken before this change. To reproduce them, run
  the script at `c56326d3b`.

The plan's handoff page is deleted with this ruling. Two of its items outlive it:

- Whether `.claude/rules/docker.md` should allow named volumes again is the operator's
  decision. `hosts/lib/tests/_compose_tree.py:bind_problems` refuses every volume that is not
  a bind, so restoring them means loosening that census as well.
- The project-board row of [#8787](https://github.com/DanielH2018/server/issues/8787) needs
  `findings.py sync-board 8787`, once the operator grants the `gh` token `read:project`.

## Verification

Both shares move after each batch. A batch that adds citations and moves neither share is
inert.

## Risks and what is not verified

- Prose that cites nothing and names nothing stays undetected. The sweep shrinks it.
- The sweep raised the number of notice rows to 404 unedited pairs in 30 days, from G9's 47.
  Nobody has measured how many of the printed rows a session re-reads.

## Complexity delta

Removes typed facts and two reviewer tiers. Adds citations, tests and rows.
