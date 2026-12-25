# Comments and stated facts: measurements and a proposal (2026-12-25)

**Recommendation: cut comments to a short, checked budget.** A `#` comment gets two lines, a
docstring gets one, and a check fails anything longer. That deletes about 73,000 of 120,000
comment lines. Short comments stay because they are rarely wrong: 2 of 111 one-line comments
in a random sample were wrong, against 19 of 99 longer ones.

The `headlamp` role is done as a pilot in the pull request that carries this page. Nothing else
has changed, and the sweep waits for the operator's answer.

## What the repo holds

Comments are 120,226 of 558,606 non-blank lines (22%), and 28% of the bytes a session reads.
Of the comment lines, 72% are Python docstrings, which both comment sweeps in November left mostly alone.

| Kind | Lines | Share |
|---|---:|---:|
| Docstrings and shell function headers | 86,517 | 72% |
| Explanation in `#` and Jinja comments | 24,296 | 20% |
| `DECIDED:` rulings | 5,294 | 4% |
| Script headers that `--help` prints | 2,064 | 2% |
| Data a tool reads: pins, linter directives, `# fact:` | 2,045 | 2% |
| `TODO` | 10 | 0% |

| Directory | Comment lines | Of which explanation |
|---|---:|---:|
| `scripts/` | 56,508 | 5,339 |
| `k8s/` | 23,538 | 9,436 |
| `hosts/` | 20,021 | 6,228 |
| `tests/` | 14,215 | 1,347 |
| `.claude/` | 3,515 | 369 |
| Everything else, mostly CI and root config | 2,429 | 1,577 |

- The count covers tracked code, config and templates. It leaves out Markdown, `docs/`,
  encrypted secrets, vendored files and schemas.
- History is folded into explanation. A word filter marked 344 lines as history, and most of
  the 20 I read were not. The November sweeps removed the rest.
- `#` comments fell from 49,000 lines on 2026-11-18 to 32,000 on 2026-12-05, and have held
  there. Docstrings grew from 75,000 to 86,000 lines over the same period.

## How often they are wrong

I drew 210 blocks at random with a fixed seed: 120 of 13,009 explanation comments, 60 of 7,871
docstrings with a body, and 30 of 8,434 one-paragraph docstrings. Five agents graded them, each
opening the code and any other file the comment names. I graded 25 blind and agreed on 20.

| Verdict | `#` comments (120) | Docstrings with a body (60) | One-paragraph docstrings (30) |
|---|---:|---:|---:|
| Wrong | 8 (7%, range 3–13%) | 13 (22%, range 13–34%) | 0 (range 0–11%) |
| Only restates the code | 13 | 1 | 13 |
| True and useful, nothing depends on it | 54 | 23 | 13 |
| A constraint the code cannot show | 45 | 23 | 4 |

- **About 2,600 comments in the repo are wrong**, somewhere between 1,400 and 4,400. Three of
  the 21 wrong ones are borderline wording.
- **20 of the 21 make a claim about something elsewhere**: another file, a test, a tool or a
  deleted program. The one exception is borderline.
- **Being wrong matters sometimes.** `k8s/roles/netpol-baseline/defaults/main.yml` says that
  deleting the template leaves the live policy enforcing. Flux applies that role with pruning
  on, so it would delete the policy.
- **Length is a proxy, not a cause.** A longer comment makes more claims. Counted per
  line, the error rate is 2% to 8% at every length, so cutting lines cuts errors with them.
- **Of the 72 constraints, a test or schema holds 40.** The other 32 had no guard, or none the
  graders could confirm.

## What the facts machinery does, costs and catches

It guards the instruction files, not the comments. Only one advisory list reads comments, and it
cannot read docstrings. `detach_notify` was deleted, and at least seven comments and docstrings
still name it.

| Part | What it caught | Cost | Verdict |
|---|---|---|---|
| Citation and removed-name lint (`facts-lint-changed`) | 12 settled findings in five weeks of sessions, outside three bulk runs: 10 corrected a doc, 1 went with its deleted doc, 1 left the doc alone | 1.6 s a commit | Keep |
| Stated values (`regen-doc-values`, 69 rows) | 14 failed runs in 5 sessions; it repairs the number itself | 0.6 s a commit | Keep |
| Diff notice in CI (`scripts/lib/facts/notice.py`) | 0 false sentences in the 50 rows graded for the 2026-12-16 ruling, and 3 in 48 on 2026-11-13 | About 1,100 lines with its tests and CI steps, 3 s a run | Delete |
| Removed-name advice on comments | 12 of 54 rows were real when graded | Part of `scripts/lib/facts/removed.py` | Delete |

The library and its tests are 5,487 lines. A comment sweep makes the lint noisier while it runs:
one November commit drew 20 findings because the deleted comment was the last file naming a
thing, and 7 of them changed a doc.

## The options

| | (a) Remove nearly all | (b) Keep, and check for drift | (c) A budget (recommended) |
|---|---|---|---|
| Comment lines left | About 14,000 | 120,000 | About 47,000 |
| Sampled wrong comments dealt with | 21 of 21 | 3 of 21 | 14 of 21 in deleted text; the other 7 need a reader |
| What is lost | Every constraint, 32 of 72 without a confirmed guard | Nothing | Explanation, and any constraint the sweep misses |
| The check | Refuse any untagged comment | Resolve every name a comment uses | Refuse a long comment |
| Checks that go | The comment-advice code, three comment rules, docstring lint | None | The comment-advice code, two docstring lint rules |
| Size | 106,000 lines | A new tool | 73,000 lines in 3,227 files |

- **(b) does not work.** I built a prototype that flags a name in backticks that no code holds. It
  raised 834 hits and found 3 of the 21 wrong comments. By eye, about 6 of 40 random hits were
  stale. A check can tell that a name is gone, not that a sentence is false.
- **(a) loses warnings nothing else holds.** An example is the note in
  `.github/workflows/pytest-sweep.yml` on why one tool must stay out of `pyproject.toml`: it
  pins a `pydantic` older than the project allows.
- **(c) does not prove the remaining comments true.** It leaves fewer claims, each beside the
  code it governs. Its check cannot tell a useful short comment from an idle one.

Deleting the diff notice does not depend on this choice. It can go under any option.

## How a sweep proves it changed nothing

1. **Python:** the syntax tree with docstrings removed is equal before and after.
2. **YAML:** the loaded documents are equal.
3. **Templates and shipped scripts:** render the role or host package before and after, and list
   every difference. Only comment text inside a payload may differ.
4. **`--help`:** module docstrings that a script prints whole are exempt, so its output holds.

## The pilot: `k8s/roles/headlamp`

- Comment lines went from 215 to 73. Of those, 25 are a script's `--help` text.
- All three Python files have the same syntax tree, and the defaults load to the same YAML.
- The rendered role differs in one place: a docstring in the verify Job's script. That renames
  the Job, so Flux runs the self-test once when it lands. The Deployment is identical.
- The check is one row, `comments-fit-the-budget`, in `tests/repo/_comment_provenance_rows.py`.
  It fails on the role as it was and passes on the role as it is.
- One recipe moved from a comment to the role's docs page: how to finish a plugin update.

## If the answer is yes

1. Change the comment rules in the dotfiles repo first. `python.md` asks for `Args:` and
   `Returns:` sections, so sessions would write long docstrings back.
2. Sweep in this order, adding each directory to the check as it finishes:

    | Step | Lines cut | Files | Effect on live services |
    |---|---:|---:|---|
    | Tests | 25,500 | 1,837 | None |
    | `scripts/` | 30,500 | 591 | A few files also ship in packages and pods |
    | k8s, hosts and config that do not ship | 5,700 | 315 | None expected |
    | Files that ship | 11,500 | 484 | Host packages rebuild and some pods restart, so batch by role |

3. Wait for the open pull requests that overlap. On 2026-12-25 they touch 476 of these files,
   most of them in the Docker removal and the two alert-rule changes.
4. Read each docstring body before deleting it. About 1,200 bodies probably carry a constraint
   with no confirmed test, and those move to a short comment at the line they govern.
5. Delete the diff notice and the comment advice in their own pull request, and record the
   ruling as an ADR that amends ADR-0023 and ADR-0031.

## The question

**Should I apply the budget to the whole repo, including cutting every docstring to one line?**
I recommend yes. The docstrings are 65,600 of the 73,000 lines, so leaving them out keeps most
of the volume and the group with the highest error rate.
