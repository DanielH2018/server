# G7 — A PR that removes a name fails while a doc or comment still uses it

Status: DONE. Steps 1 to 4 built the shared predicate, the heading pointer guard, the two
new target classes as advice, and the rename fixer. Step 5 closed on 2026-12-16 with both
classes as advice: 42 of 54 comment rows were false alarms, or 78%, against a bar of 20%.
*Step 5 result* below has every row.

Depends on: the tree rename of
[#8186](https://github.com/DanielH2018/server/issues/8186), which landed on 2026-11-13.

Unblocks: [G9](g9-blocking-gate.md), whose replay reads the doc set this slice defines,
and [G11](g11-binding-sweep.md), which sweeps that set.

[ADR-0031](../../adr/0031-each-kind-of-fact-has-one-stateless-detector.md) records the
decision this slice serves.

## Goal and exit criterion

The largest class of stale-fact escape is a doc or comment that still names a thing a PR
removed or renamed. This slice widens two rules that exist, so the PR that removes the
name fails. `facts-lint-changed` runs both rules at commit time, and CI's hooks job runs
them on every PR.

Exit: a commit that deletes a function named in a skill and in a code comment fails the
hook, and the hook names both lines.

## Baseline at `4d85f67c5`

- The lint finds its docs through `repo_docs` in `scripts/lib/facts/citations.py`. The
  notice finds its docs through its own `CLAUDE.md` basename filter in
  `scripts/lib/facts/notice.py`. Both read `CLAUDE.md` only.
- `vanished-identifier` reads `CLAUDE.md` sections. It counts a name as present when any
  tracked non-Markdown file holds it, so a surviving comment keeps the name alive.
- At least six of the ten open stale-fact findings were removed or renamed names, in docs
  and comments the rule does not read.

## Design

- **One doc set.** One predicate in `citations.py` replaces both definitions. It covers
  `CLAUDE.md`, `.claude/rules`, skills and agents, so the lint, the notice and the replay
  read the same files. G5 declined this widening because it changed an interface G1 and
  G2 were building on, and both are done. The `facts-lint-changed` hook's file pattern
  follows the predicate.
- **Two more target classes.** Beside instruction-file sections the rule reads live docs
  and code comments. A live doc is any Markdown file that is no instruction file and sits
  outside `docs/archive/`, the ADRs, the slice plans and the generated pages. The rule
  skips text under `**HISTORY —` and `generated_from` blocks. It stays driven by the PR's
  own diff, so it needs no state.
- **A comment names a token, and holds none for its own class.** Only a full-line `#` or
  `//` comment counts as a comment, and a docstring counts as code. A name removed only
  from a comment line seeds no finding. A comment finding reports `file:line`. A comment
  has no backticks, so its token needs an underscore, a dot or two hyphens.
- **A doc's name is held by any non-Markdown content, comments included.** The plan first
  let a comment hold nothing for docs too. Step 3 measured that change and dropped it.
- **A ramp.** Each new class is advice: `scripts/dev/repo_guards.py` prints it after its
  guards and changes no exit code. A warning in a hook that passes reaches nobody, which
  is what G9 found for the notice. A class becomes an error once fewer than one graded row
  in five is a false alarm.
- **One read of the tree.** The rule holds every tracked non-Markdown file in memory and
  answers from there. One `git grep` per token scans the tree each time: the first build
  took 5 minutes over a 150-commit range that removed 3,600 tokens, and the in-memory read
  takes 7 seconds. The commit hook reads the tree only when an instruction file names a
  removed token.
- **A heading pointer.** A doc that sends its reader to one part of another doc writes the
  doc's path in backticks and the part's name in italics. A docs guard fails when the doc
  is not tracked, or when no heading or bold lead-in in it holds that text
  ([#8221](https://github.com/DanielH2018/server/issues/8221) is this class). The plan
  first named two other shapes, `<doc>#<heading text>` in backticks and a link's slug. The
  instruction files held none of the first and one of the second, so the guard reads the
  shape the tree uses. It is a guard and not a citation form, because a form would make
  every edit under the heading a notice row, and G9 measured what such rows are worth.
  The guard skips the plans under `docs/target-architecture/`, which point at the tree as
  it stood when each was written.
- **A rename fixer.** `fact_status.py mv <old> <new> [--root <dir>]` rewrites the
  references a rename left behind. A session runs it; no hook does. It rewrites the places
  the removed-name rules read: instruction files, live docs and full-line comments. It
  skips `**HISTORY —` text, generated blocks and archives. `--root` points it at a store
  outside the repo, such as the memory store on daniel-box. Under a moved directory it
  rewrites a reference only when the resulting path is tracked, because a directory
  seldom moves whole.

```diff
 scripts/lib/facts/
   citations.py
-    repo_docs(): CLAUDE.md only
+    is_fact_doc(path): CLAUDE.md, .claude/rules, skills, agents; repo_docs() calls it
+    heading_pointers(), names_a_part(): a doc path, then a part's name in italics
   notice.py
-    Tree.docs: its own CLAUDE.md basename filter
+    Tree.docs: calls is_fact_doc
   lint.py, removed.py
-    vanished-identifier: reads CLAUDE.md sections
-    still_present(): one git grep per token
+    Code: the tracked non-Markdown tree, read once; holds(), comment_uses()
+    vanished_advice(): live docs and code comments, printed by repo_guards.py
+    a class is advice until its replay sample grades under 20% false alarms
+  renames.py     move(): rewrite one old-to-new mapping in docs and comments
 scripts/dev/fact_status.py
+  mv <old> <new> [--root <dir>] [--dry-run]
 prek: facts-lint-changed
+  its files pattern follows is_fact_doc
 tests/repo/docs/test_documented_paths_exist.py
+  every heading pointer in the live docs names a part that exists
```

## Steps, as PRs

1. The shared predicate. The lint reads rules, skills and agents, and the errors it finds
   there are fixed in this PR. Done: the widened lint found one error and four warnings.
   At `1559855d5` the doc set is 109 files and 577 sections, 258 of which cite nothing.
   The 30-day replay shows 98 moved rows over it, against 93 over `CLAUDE.md` alone.
2. The heading pointer guard. Done: at `4356e0993` the live docs and instruction files
   held 85 pointers. 2 were stale and both were real: a skill named a heading that
   `docs/deploy/landing/landing.md` had renamed, and a runbook named a doc by its path from before the
   tree rename. The PR fixes both.
3. The two new target classes, as advice. Done: *Step 3 result* below has the replay and
   the graded samples.
4. `fact_status.py mv`. Done. On the tree at `fc561e541` a dry run of the mapping
   `ansible/tests` to `tests` finds 68 references in 53 files, and every one lands on a
   tracked path. On the memory store the same mapping finds 7 it can rewrite and leaves 5,
   all under `ansible/tests/setup/`, whose tests moved somewhere else.
5. One PR per target class that the graded replay clears, turning its warnings into
   errors. *Operator ruling* narrows this to the comment class. Closed: the class did not
   clear the bar, so no class became an error.

## Step 3 result

A replay ran the widened rule over the 1,896 first-parent commits of the 30 days to
2026-11-14, with each commit's parent as the base. A spread sample of each class was
graded: a row is a false alarm when the sentence or comment it names was not stale.

| Class | Rows | Commits | Graded | False alarms |
|---|---|---|---|---|
| Live docs, name held by nothing | 184 | 53 | 19 | 6, or 32% |
| Live docs, name held only by a comment | 61 | 25 | 6 | 5, or 83% |
| Comments, any identifier shape | 847 | 141 | 25 | 12, or 48% |
| Comments, the narrowed shape | 444 | 94 | 31 | 5 to 8, or 16% to 26% |

- **Neither class is under the bar, so both ship as advice.** The comment class is close:
  five of its rows are false alarms, and three more could be graded either way.
- **The comment-holder change is dropped for docs.** A name that survives only in comments
  was an external one in five of six rows, such as `SUDO_ASKPASS` and `kern.log`.
- **The narrowed shape removes 403 comment rows.** Eleven of the twelve false alarms in
  the first comment sample were hyphenated English compounds, such as `pre-migration`.
- **The doc false alarms are sentences about the past.** Four of the six say the thing is
  gone, without the `**HISTORY —` marker. The other two name an upstream file and a host
  path.
- **The plans, the archive and the ADRs stay out.** The plans alone gave 3,437 rows, and
  they describe the tree as it stood when each was written.
- The window held the host migration and the tree rename, so a quiet month gives fewer
  rows. One session graded every row.

On master at `8140e8cf9` the advice over the last 150 commits lists 53 removed names in 74
places. 43 of the names are paths under `ansible/` in comments that the tree rename left
behind.

The step 3 replay was a scratch program: it held each commit's tree in memory and updated it
per commit, in 98 seconds. Step 5 needs a second measurement, so the comment class's replay
joined `fact_status.py report` (`scripts/lib/facts/replay.py:comment_replay`).

## The replay in `report`

`fact_status.py report` no longer runs this replay. Step 5 was its one reader, so the PR for
[#12257](https://github.com/DanielH2018/server/issues/12257) deleted `comment_replay`, its
render, its tests and the `--no-replay` flag. To measure again, restore
`scripts/lib/facts/replay.py` and `scripts/lib/tests/facts/test_facts_comment_replay.py`
from `fc390c22c`, then wire `comment_replay` back into `scripts/lib/facts/report.py` and
`--no-replay` back into `scripts/dev/fact_status.py` as that commit has them. The rest of
this section describes the replay as it ran.

The replay calls `scripts/lib/facts/removed.py:stale_comment_uses`, the function the advice
calls, so the class a grading measures is the class that would block. It reads the tree once
at the window's first base and then moves it commit by commit.

Run over this page's step 3 window with `--until 2026-11-14`, it took 121 seconds. It listed
387 rows over 91 commits, out of 1,890 commits, against the scratch program's 444 rows over 94
commits, out of 1,896. The scratch program was not kept, so the gap has no line-by-line
explanation. The two windows differ by six commits, and 13 sampled commits gave the same rows
from a fresh read of each commit's whole tree, so the replay's moving tree does not drift.

The measurement that step 5 graded:

```sh
uv run python scripts/dev/fact_status.py report --until 2026-12-15 --days 30 --json
```

The `comment_replay.rows` list in its output holds each row as its commit, the removed name,
and `path:line` at that commit. The session that grades it is not the session that built the
replay.

## Operator ruling, 2026-11-15

The operator approved step 5 for the comment class only, on these terms:

- **The live-doc class stays advice.** It graded 32% false alarms, and most were correct
  sentences about the past without the `**HISTORY —` marker. Blocking them would teach
  sessions to add the marker by reflex.
- **The comment class is the candidate.** It graded 16% to 26%, and the advice it gives
  is not acted on: 43 of the 53 names on master are `ansible/` paths in comments. A false
  alarm costs a minute's edit, and `fact_status.py mv` fixes most real ones.
- **The second window is 2026-11-15 to 2026-12-14**, a month with no migration in it.
- **At least 50 comment rows are graded**, by a session other than the one that moved the
  replay into `fact_status.py report`.
- **The bar stays at 20%.** Under it, the comment class becomes an error in
  `facts-lint-changed`. Over it, step 5 closes and both classes stay advice, as the
  notice did in G9.
- **No bypass flag.** A blocked commit clears by fixing the comment or running
  `fact_status.py mv`.

## Step 5 result

**42 of the 54 comment rows were false alarms. That is 78%, against the bar of 20%.** Step 5
closes under the operator's ruling, and both classes stay advice. The result is not close:
two rows could be graded either way, and they move the share only between 76% and 80%.

The command in *The replay in `report`* ran on 2026-12-16 at `c56326d3b`. It read 1,674
first-parent commits, `3f1d047cc` to `5bcf90302`, and listed 54 rows over 22 commits with no
crashes. The session wrote its rules down before it read a row:

- It grades every row when there are 150 or fewer, so this is the whole window and no sample.
- A row is a false alarm when the comment was not stale at that commit. A comment that is true
  but of little use is a false alarm too.
- It reads each comment in the tree at the row's commit, not in today's tree.

| Count | Rows | False alarms |
|---|---|---|
| Every row | 54 | 42, or 78% |
| One per commit and name | 42 | 32, or 76% |
| The name left code | 19 | 9, or 47% |
| The name left prose the rule reads as code | 35 | 33, or 94% |

- **Most rows come from prose that moved.** The rule reads a docstring, a Jinja `{# #}`
  comment and a `description` string as code. When a role moves to a Python builder, its Jinja
  comments become `#` comments, so each name they hold reads as removed from code. The 14
  rows that moved from Jinja or a string into a builder are of this kind.
- **Reading that prose as comments would not clear the bar.** The 19 rows whose name left code
  are still 47% false alarms. Most of the nine false ones name something outside the tree,
  such as Debian's `aide.conf`.
- **Eight of the 12 stale rows are one commit.** `ee6dd2fa6` moved the docs pages into
  directories, and eight comments kept the old paths.
- **The stale comments went without a block.** On 2026-12-16, master held one of the 12, the `prune-artifacts.sh` comment in
  `hosts/components/claude-code/templates/sync-artifacts.sh.j2`
  ([#12256](https://github.com/DanielH2018/server/issues/12256)).

The step 3 sample graded 16% to 26%. The tree rename fell in that window and left many paths
that were truly gone, which probably explains the gap. This window held the docs move and no
tree rename.

One session graded every row, and no second grader checked it. The advice was already in
force, so a comment that a session fixed before its PR merged gives no row here. The share
measures what the advice left behind, not everything it printed.

| # | Commit | Name | Comment | Grade | Why |
|---|---|---|---|---|---|
| 1 | [`6f67d9a96`](https://github.com/DanielH2018/server/commit/6f67d9a96f899664cb7ae9317eb2a26e5fa9fc7d) | `agent_logic.run_record` | [renovate_agent.py, line 67](https://github.com/DanielH2018/server/blob/6f67d9a96/hosts/components/renovate-agent/files/renovate_agent.py#L67) | false alarm | `agent_logic.py` still defines `run_record`; the script imports it by name |
| 2 | [`6f67d9a96`](https://github.com/DanielH2018/server/commit/6f67d9a96f899664cb7ae9317eb2a26e5fa9fc7d) | `ansible.cfg` | [test_root_entries_are_tracked_or_expected.py, line 27](https://github.com/DanielH2018/server/blob/6f67d9a96/tests/repo/test_root_entries_are_tracked_or_expected.py#L27) | stale, arguable | the name is in a correct sentence about the past, but the comment says `initial_setup` tasks delete the file, and that role is gone |
| 3 | [`3dfa066f6`](https://github.com/DanielH2018/server/commit/3dfa066f67339d2fd6f40575a578ff0fb36208dd) | `H5.2a3` | [component.yml, line 2](https://github.com/DanielH2018/server/blob/3dfa066f6/hosts/components/pi-compose/component.yml#L2) | false alarm | a slice code the plan still defines; only a test docstring dropped it |
| 4 | [`3dfa066f6`](https://github.com/DanielH2018/server/commit/3dfa066f67339d2fd6f40575a578ff0fb36208dd) | `H7.41b` | [component.yml, line 1](https://github.com/DanielH2018/server/blob/3dfa066f6/hosts/components/builder/component.yml#L1) | false alarm | a slice code, in a true sentence about who installed the builder |
| 5 | [`3dfa066f6`](https://github.com/DanielH2018/server/commit/3dfa066f67339d2fd6f40575a578ff0fb36208dd) | `H7.41b` | [component.yml, line 2](https://github.com/DanielH2018/server/blob/3dfa066f6/hosts/components/builder/component.yml#L2) | false alarm | the same comment block as the row above |
| 6 | [`3dfa066f6`](https://github.com/DanielH2018/server/commit/3dfa066f67339d2fd6f40575a578ff0fb36208dd) | `H7.41b` | [component.yml, line 99](https://github.com/DanielH2018/server/blob/3dfa066f6/hosts/components/builder/component.yml#L99) | false alarm | a slice code dating what the old role installed |
| 7 | [`3dfa066f6`](https://github.com/DanielH2018/server/commit/3dfa066f67339d2fd6f40575a578ff0fb36208dd) | `H7.41b` | [component.yml, line 2](https://github.com/DanielH2018/server/blob/3dfa066f6/hosts/components/failure-alert/component.yml#L2) | false alarm | a slice code beside the plan's path |
| 8 | [`3dfa066f6`](https://github.com/DanielH2018/server/commit/3dfa066f67339d2fd6f40575a578ff0fb36208dd) | `H7.41b` | [package.yml, line 46](https://github.com/DanielH2018/server/blob/3dfa066f6/hosts/daniel-box/package.yml#L46) | false alarm, arguable | the slice code is right; the next sentence, that other timers stay with Ansible until H7, had run out |
| 9 | [`181487fc4`](https://github.com/DanielH2018/server/commit/181487fc4c4b6f2703843552d2d83dd1c255c903) | `etc/ssh/ssh_host_ed25519_key.pub` | [secret.yaml.j2, line 11](https://github.com/DanielH2018/server/blob/181487fc4/k8s/roles/pi-peer-backup/templates/secret.yaml.j2#L11) | false alarm | a path on the Pi, in a command that still works |
| 10 | [`5137acde7`](https://github.com/DanielH2018/server/commit/5137acde712d552ab5bc4c20ffa9be3f2b7f3e9c) | `bridge.streaks.apply_startup_grace` | [bridge-exporter.yaml, line 297](https://github.com/DanielH2018/server/blob/5137acde7/k8s/roles/observability/files/rules/bridge-exporter.yaml#L297) | stale | `streaks.py` no longer defines `apply_startup_grace` |
| 11 | [`eea683639`](https://github.com/DanielH2018/server/commit/eea6836394ca3ff2fbc31175f23c5b17fcd5645f) | `validate-k8s-manifests` | [main.yml, line 22](https://github.com/DanielH2018/server/blob/eea683639/k8s/roles/janitorr/defaults/main.yml#L22) | stale | the commit folded the `validate-k8s-manifests` hook into another |
| 12 | [`45f0f7530`](https://github.com/DanielH2018/server/commit/45f0f7530c393f0e31e7977b1ba37f5e08701db7) | `MediaCleaner-10.10.7.zip` | [main.yml, line 222](https://github.com/DanielH2018/server/blob/45f0f7530/k8s/roles/jellyfin/defaults/main.yml#L222) | false alarm | an upstream release asset |
| 13 | [`45f0f7530`](https://github.com/DanielH2018/server/commit/45f0f7530c393f0e31e7977b1ba37f5e08701db7) | `SHASUMS256.txt` | [component.yml, line 65](https://github.com/DanielH2018/server/blob/45f0f7530/hosts/components/claude-code/component.yml#L65) | false alarm | a file in the Node.js release |
| 14 | [`45f0f7530`](https://github.com/DanielH2018/server/commit/45f0f7530c393f0e31e7977b1ba37f5e08701db7) | `SHASUMS256.txt` | [main.yml, line 128](https://github.com/DanielH2018/server/blob/45f0f7530/k8s/roles/code-server/defaults/main.yml#L128) | false alarm | a file in the Node.js release |
| 15 | [`45f0f7530`](https://github.com/DanielH2018/server/commit/45f0f7530c393f0e31e7977b1ba37f5e08701db7) | `shemanaev/jellyfin-plugin-repo` | [main.yml, line 235](https://github.com/DanielH2018/server/blob/45f0f7530/k8s/roles/jellyfin/defaults/main.yml#L235) | false alarm | an upstream GitHub repository |
| 16 | [`6caf5d435`](https://github.com/DanielH2018/server/commit/6caf5d435c2016844ba5a05230e33f40cd76408f) | `spec.name` | [longhorn-recurringjob.yaml.j2, line 19](https://github.com/DanielH2018/server/blob/6caf5d435/k8s/roles/longhorn-backup/templates/longhorn-recurringjob.yaml.j2#L19) | false alarm | a Longhorn field; the removed line was Python's `spec.name` |
| 17 | [`4e2e1634c`](https://github.com/DanielH2018/server/commit/4e2e1634ccce66426115e1fd94f68e2af3865e9a) | `ordering.verify_timeout` | [job.yaml.j2, line 71](https://github.com/DanielH2018/server/blob/4e2e1634c/k8s/roles/crowdsec/templates/verify/job.yaml.j2#L71) | false alarm | `ordering.py` still defines `verify_timeout` |
| 18 | [`4e2e1634c`](https://github.com/DanielH2018/server/commit/4e2e1634ccce66426115e1fd94f68e2af3865e9a) | `ordering.verify_timeout` | [gravity.yaml.j2, line 52](https://github.com/DanielH2018/server/blob/4e2e1634c/k8s/roles/pihole/templates/verify/gravity.yaml.j2#L52) | false alarm | `ordering.py` still defines `verify_timeout` |
| 19 | [`fe28d6a3f`](https://github.com/DanielH2018/server/commit/fe28d6a3fc8c8e390695221e95aaf20eda1cd3f1) | `observability/prometheus.yaml.j2` | [networkpolicy-prometheus.yaml.j2, line 84](https://github.com/DanielH2018/server/blob/fe28d6a3f/k8s/roles/netpol-baseline/templates/networkpolicy-prometheus.yaml.j2#L84) | false alarm | the template exists, under `observability/templates/` |
| 20 | [`a7f0f8f1d`](https://github.com/DanielH2018/server/commit/a7f0f8f1dfc39f42b66f3f84ca91488b9860e2a8) | `session.redis.host` | [networkpolicy-redis.yaml.j2, line 3](https://github.com/DanielH2018/server/blob/a7f0f8f1d/k8s/roles/authelia/templates/networkpolicy-redis.yaml.j2#L3) | false alarm | an Authelia setting the role still writes as nested YAML |
| 21 | [`16bce742f`](https://github.com/DanielH2018/server/commit/16bce742f9fba733e9919cec1ecce2fefb4b1223) | `.couch` | [local.ini.j2, line 5](https://github.com/DanielH2018/server/blob/16bce742f/k8s/roles/livesync/templates/config/local.ini.j2#L5) | false alarm | CouchDB's file suffix; the commit moved the comment |
| 22 | [`f6e29f88b`](https://github.com/DanielH2018/server/commit/f6e29f88b7fdcf56268d46ff57f4a1f6c8cb03fe) | `..data` | [Dockerfile.j2, line 11](https://github.com/DanielH2018/server/blob/f6e29f88b/k8s/roles/homelab-mcp/templates/Dockerfile.j2#L11) | false alarm | the kubelet's `..data` symlink |
| 23 | [`f6e29f88b`](https://github.com/DanielH2018/server/commit/f6e29f88b7fdcf56268d46ff57f4a1f6c8cb03fe) | `..data` | [livesync-gate-secret.yaml.j2, line 4](https://github.com/DanielH2018/server/blob/f6e29f88b/k8s/roles/traefik/templates/livesync-gate-secret.yaml.j2#L4) | false alarm | the kubelet's `..data` symlink |
| 24 | [`f6e29f88b`](https://github.com/DanielH2018/server/commit/f6e29f88b7fdcf56268d46ff57f4a1f6c8cb03fe) | `..data` | [static-config.yaml.j2, line 148](https://github.com/DanielH2018/server/blob/f6e29f88b/k8s/roles/traefik/templates/static-config.yaml.j2#L148) | false alarm | the kubelet's `..data` symlink |
| 25 | [`66689712b`](https://github.com/DanielH2018/server/commit/66689712bae69aa556241c26334b96be7252473c) | `etc/aide/aide.conf` | [aide.conf, line 1](https://github.com/DanielH2018/server/blob/66689712b/hosts/components/aide-scan/files/aide.conf#L1) | false alarm | Debian's own file, which the comment says is not read |
| 26 | [`66689712b`](https://github.com/DanielH2018/server/commit/66689712bae69aa556241c26334b96be7252473c) | `etc/aide/aide.conf` | [aide-check.sh.j2, line 104](https://github.com/DanielH2018/server/blob/66689712b/hosts/components/aide-scan/templates/aide-check.sh.j2#L104) | false alarm | Debian's own file, which the comment says is not used |
| 27 | [`ee6dd2fa6`](https://github.com/DanielH2018/server/commit/ee6dd2fa65193fd397079b7b014b88c0ab8019be) | `docker-engine-pins-and-runtime.md` | [containerd-go-runtime.conf.j2, line 2](https://github.com/DanielH2018/server/blob/ee6dd2fa6/hosts/components/pi-docker/templates/containerd-go-runtime.conf.j2#L2) | stale | the comment says the page is at the root of `docs/`; the commit moved it into a directory |
| 28 | [`ee6dd2fa6`](https://github.com/DanielH2018/server/commit/ee6dd2fa65193fd397079b7b014b88c0ab8019be) | `docker-engine-pins-and-runtime.md` | [dockerd-go-runtime.conf.j2, line 2](https://github.com/DanielH2018/server/blob/ee6dd2fa6/hosts/components/pi-docker/templates/dockerd-go-runtime.conf.j2#L2) | stale | the comment says the page is at the root of `docs/`; the commit moved it into a directory |
| 29 | [`ee6dd2fa6`](https://github.com/DanielH2018/server/commit/ee6dd2fa65193fd397079b7b014b88c0ab8019be) | `homepage-widgets-and-layout.md` | [services.yaml.j2, line 279](https://github.com/DanielH2018/server/blob/ee6dd2fa6/k8s/roles/homepage/templates/config/services.yaml.j2#L279) | stale | the comment says the page is at the root of `docs/`; the commit moved it into a directory |
| 30 | [`ee6dd2fa6`](https://github.com/DanielH2018/server/commit/ee6dd2fa65193fd397079b7b014b88c0ab8019be) | `hypervisor-libvirt-internals.md` | [etcd-restore-drill-vm.sh.j2, line 49](https://github.com/DanielH2018/server/blob/ee6dd2fa6/hosts/components/hypervisor/templates/etcd-restore-drill-vm.sh.j2#L49) | stale | the comment says the page is at the root of `docs/`; the commit moved it into a directory |
| 31 | [`ee6dd2fa6`](https://github.com/DanielH2018/server/commit/ee6dd2fa65193fd397079b7b014b88c0ab8019be) | `longhorn-upgrade.md` | [longhorn-storageclass.yaml, line 13](https://github.com/DanielH2018/server/blob/ee6dd2fa6/k8s/roles/longhorn/files/patches/longhorn-storageclass.yaml#L13) | stale | the comment says the page is at the root of `docs/`; the commit moved it into a directory |
| 32 | [`ee6dd2fa6`](https://github.com/DanielH2018/server/commit/ee6dd2fa65193fd397079b7b014b88c0ab8019be) | `pi-host-tuning-record.md` | [60-homelab-pi.conf, line 13](https://github.com/DanielH2018/server/blob/ee6dd2fa6/hosts/components/pi-tuning/templates/60-homelab-pi.conf#L13) | stale | the comment says the page is at the root of `docs/`; the commit moved it into a directory |
| 33 | [`ee6dd2fa6`](https://github.com/DanielH2018/server/commit/ee6dd2fa65193fd397079b7b014b88c0ab8019be) | `pi-host-tuning-record.md` | [watchdog-dropin.conf, line 12](https://github.com/DanielH2018/server/blob/ee6dd2fa6/hosts/components/pi-tuning/units/watchdog-dropin.conf#L12) | stale | the comment says the page is at the root of `docs/`; the commit moved it into a directory |
| 34 | [`ee6dd2fa6`](https://github.com/DanielH2018/server/commit/ee6dd2fa65193fd397079b7b014b88c0ab8019be) | `secret-rotation.md` | [deployment.yaml.j2, line 60](https://github.com/DanielH2018/server/blob/ee6dd2fa6/k8s/roles/crowdsec/templates/deployment.yaml.j2#L60) | stale | the comment says the page is at the root of `docs/`; the commit moved it into a directory |
| 35 | [`8c6723ec8`](https://github.com/DanielH2018/server/commit/8c6723ec8830fc604f91029eb736af727148e513) | `...groups` | [test_k8s_headlamp_oidc.py, line 38](https://github.com/DanielH2018/server/blob/8c6723ec8/tests/k8s/edge/test_k8s_headlamp_oidc.py#L38) | false alarm | an ellipsis before a scope name; the removed line was JavaScript's spread |
| 36 | [`8c6723ec8`](https://github.com/DanielH2018/server/commit/8c6723ec8830fc604f91029eb736af727148e513) | `CLAUDE_ARTIFACT_RETENTION_DAYS` | [main.yml, line 38](https://github.com/DanielH2018/server/blob/8c6723ec8/k8s/roles/artifacts/defaults/main.yml#L38) | false alarm | a setting in the dotfiles, where it still exists |
| 37 | [`8c6723ec8`](https://github.com/DanielH2018/server/commit/8c6723ec8830fc604f91029eb736af727148e513) | `prune-artifacts.sh` | [sync-artifacts.sh.j2, line 6](https://github.com/DanielH2018/server/blob/8c6723ec8/hosts/components/claude-code/templates/sync-artifacts.sh.j2#L6) | stale | the dotfiles deleted the script on 2026-10-22 |
| 38 | [`b1cab7187`](https://github.com/DanielH2018/server/commit/b1cab71879a9d8dd0a02869471ae6cf28bb0bf27) | `runtime.GOMAXPROCS` | [kubernetes-crd-definition-v1.yml, line 2044](https://github.com/DanielH2018/server/blob/b1cab7187/k8s/roles/traefik-crds/files/upstream/kubernetes-crd-definition-v1.yml#L2044) | false alarm | Go's runtime, in a vendored CRD |
| 39 | [`9a4fcc431`](https://github.com/DanielH2018/server/commit/9a4fcc43198953e4a74f9dd51c6bc9410681d8a4) | `.config.digest` | [base-pin-history.tsv, line 21](https://github.com/DanielH2018/server/blob/9a4fcc431/k8s/roles/n8n/base-pin-history.tsv#L21) | false alarm | a field of an image manifest, in a manual step that still works |
| 40 | [`08b6683d0`](https://github.com/DanielH2018/server/commit/08b6683d0d07ae1b9ed547e15de3244c8ef398c1) | `_airflow_deleted__` | [builder.py, line 315](https://github.com/DanielH2018/server/blob/08b6683d0/k8s/roles/airflow/builder.py#L315) | false alarm | an Airflow table name; the comment moved from Jinja to Python |
| 41 | [`28dc71c65`](https://github.com/DanielH2018/server/commit/28dc71c653e3e79cb0653e6c1a59b0aa6f308772) | `k8s.io/apiserver` | [builder.py, line 231](https://github.com/DanielH2018/server/blob/28dc71c65/k8s/roles/cluster-base/builder.py#L231) | false alarm | a Kubernetes package; the comment moved from Jinja to Python |
| 42 | [`28dc71c65`](https://github.com/DanielH2018/server/commit/28dc71c653e3e79cb0653e6c1a59b0aa6f308772) | `policy/generic/plugin.go` | [builder.py, line 231](https://github.com/DanielH2018/server/blob/28dc71c65/k8s/roles/cluster-base/builder.py#L231) | false alarm | a Kubernetes source file; the comment moved from Jinja to Python |
| 43 | [`fc41edf08`](https://github.com/DanielH2018/server/commit/fc41edf088028c13f8bb073141cb699f27c7293c) | `LOGURU_AUTOINIT` | [builder.py, line 470](https://github.com/DanielH2018/server/blob/fc41edf08/k8s/roles/karakeep/builder.py#L470) | false alarm | a Loguru setting; the comment moved from Jinja to Python |
| 44 | [`fc41edf08`](https://github.com/DanielH2018/server/commit/fc41edf088028c13f8bb073141cb699f27c7293c) | `src/widgets/karakeep/widget.js` | [builder.py, line 48](https://github.com/DanielH2018/server/blob/fc41edf08/k8s/roles/karakeep/builder.py#L48) | false alarm | a Homepage source file; the comment moved from Jinja to Python |
| 45 | [`32db43e36`](https://github.com/DanielH2018/server/commit/32db43e36b7c7e48ce76fac60edd97f439a97fa2) | `acl_file` | [builder.py, line 31](https://github.com/DanielH2018/server/blob/32db43e36/k8s/roles/mosquitto/builder.py#L31) | false alarm | a Mosquitto option the comment says is unset; moved from Jinja to Python |
| 46 | [`32db43e36`](https://github.com/DanielH2018/server/commit/32db43e36b7c7e48ce76fac60edd97f439a97fa2) | `out-of-memory` | [builder.py, line 13](https://github.com/DanielH2018/server/blob/32db43e36/k8s/roles/tft-assistant/builder.py#L13) | false alarm | an English compound; the comment moved from Jinja to Python |
| 47 | [`32db43e36`](https://github.com/DanielH2018/server/commit/32db43e36b7c7e48ce76fac60edd97f439a97fa2) | `out-of-memory` | [builder.py, line 40](https://github.com/DanielH2018/server/blob/32db43e36/k8s/roles/tft-assistant/builder.py#L40) | false alarm | an English compound; the comment moved from Jinja to Python |
| 48 | [`32db43e36`](https://github.com/DanielH2018/server/commit/32db43e36b7c7e48ce76fac60edd97f439a97fa2) | `state/keep/edits.db` | [builder.py, line 55](https://github.com/DanielH2018/server/blob/32db43e36/k8s/roles/tft-assistant/builder.py#L55) | false alarm | a path inside the container; the comment moved from Jinja to Python |
| 49 | [`2df75f31b`](https://github.com/DanielH2018/server/commit/2df75f31b2fa4f3a7d365f90ab2b1bebe640e4ea) | `.Nodes` | [rbac.py, line 51](https://github.com/DanielH2018/server/blob/2df75f31b/k8s/roles/traefik/builder_lib/rbac.py#L51) | false alarm | a Go call; the comment moved from Jinja to Python |
| 50 | [`2df75f31b`](https://github.com/DanielH2018/server/commit/2df75f31b2fa4f3a7d365f90ab2b1bebe640e4ea) | `_bulk_docs` | [middlewares.py, line 16](https://github.com/DanielH2018/server/blob/2df75f31b/k8s/roles/traefik/builder_lib/middlewares.py#L16) | false alarm | a CouchDB endpoint; the comment moved from a string to Python |
| 51 | [`2df75f31b`](https://github.com/DanielH2018/server/commit/2df75f31b2fa4f3a7d365f90ab2b1bebe640e4ea) | `_revs_diff` | [middlewares.py, line 15](https://github.com/DanielH2018/server/blob/2df75f31b/k8s/roles/traefik/builder_lib/middlewares.py#L15) | false alarm | a CouchDB endpoint; the comment moved from a string to Python |
| 52 | [`2df75f31b`](https://github.com/DanielH2018/server/commit/2df75f31b2fa4f3a7d365f90ab2b1bebe640e4ea) | `pem.Decode` | [cloudflare-origin-pull-ca.crt, line 14](https://github.com/DanielH2018/server/blob/2df75f31b/k8s/roles/traefik/files/cloudflare-origin-pull-ca.crt#L14) | false alarm | a Go function |
| 53 | [`2df75f31b`](https://github.com/DanielH2018/server/commit/2df75f31b2fa4f3a7d365f90ab2b1bebe640e4ea) | `pkg/provider/kubernetes/crd/client.go` | [rbac.py, line 50](https://github.com/DanielH2018/server/blob/2df75f31b/k8s/roles/traefik/builder_lib/rbac.py#L50) | false alarm | a Traefik source file; the comment moved from Jinja to Python |
| 54 | [`2df75f31b`](https://github.com/DanielH2018/server/commit/2df75f31b2fa4f3a7d365f90ab2b1bebe640e4ea) | `root-anchors.xml` | [builder.py, line 50](https://github.com/DanielH2018/server/blob/2df75f31b/k8s/roles/pihole/builder.py#L50) | false alarm | IANA's file; the comment moved from Jinja to Python |

## Verification

Each step ships a pair of tests: an input the rule accepts and one it rejects. Step 3's
replay counted rows per commit over 30 days, by target class.

## Risks and what is not verified

- One session graded the step 3 samples, and another graded step 5's rows. Neither had a
  second grader.
- Advice changes no exit code, so a session can ignore it. Neither class graded under the
  bar, so nothing stops that.
- A removed name that survives as a substring of a longer name stays silent. So does a
  doc's name that a comment still holds.

## Complexity delta

Adds one docs guard, one subcommand, one module and one advice source in
`scripts/dev/repo_guards.py`. Replaces two doc-set definitions with one, and one
`git grep` per removed token with one read of the tree. Widens one rule.
