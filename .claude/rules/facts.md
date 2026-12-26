---
paths:
  - "CLAUDE.md"
  - "**/CLAUDE.md"
  - ".claude/rules/**"
  - ".claude/skills/**/SKILL.md"
  - ".claude/agents/**"
  - "scripts/lib/facts/**"
  - "scripts/dev/fact_status.py"
---

# Fact support — how an instruction file cites what holds it up

An instruction file is a `CLAUDE.md`, a rule, a skill's `SKILL.md` or an agent
(`scripts/lib/facts/citations.py:is_fact_doc`). Bind each sentence to its home when you write
it, because no detector reaches prose that describes the tree and cites nothing.

| A sentence that | Lives in |
|---|---|
| states a value: a count, a port, a timeout | a row under `scripts/docs/doc_values_lib/`, which rewrites the value at commit time |
| states a behaviour | a test whose body carries `# fact: <doc>#<heading>`, cited as a test node |
| describes code | a symbol, YAML key or `DECIDED:` marker citation |
| records history or a decision | a `**HISTORY —` paragraph, a `# DECIDED:` marker or an ADR |
| tells the reader what to do | the sentence itself, which cites nothing |

- Never cite `file:line`: the line moves under every edit above it. Cite the symbol or marker.
- Name a pinned version by its variable, never by its value or as a cited YAML key.
- Put an issue number, or a date that changes nothing a reader does, in the commit message.
- When a name leaves the tree, edit each sentence that names it, or open its paragraph with
  `**HISTORY —`. Keep such a paragraph only where it explains a rule in force, in two sentences.

## Sections and the citation grammar

A span in backticks is a citation only in one of these forms
(`scripts/lib/facts/citations.py:_PATTERNS`): a path, where a directory keeps its slash, a Python symbol or
class member, a dotted YAML key, a test node, or a marker cited by its opening words.

```text
k8s/roles/traefik/
scripts/lib/kubectl.py:kubectl
k8s/roles/traefik/defaults/main.yml:traefik_k8s_https_port
scripts/lib/tests/k8s/test_kubectl.py::test_asking_for_staging_against_a_prod_kubectl_is_flagged
scripts/deploy_tools/land_lib/land_tags.py:DECIDED: name the changed keys
```

## Commands

`uv run python scripts/dev/fact_status.py lint` checks every section, and
`fact_status.py mv <old> <new>` rewrites the references a rename left. `docs/claude/fact-status.md`
explains each lint rule and how to resolve it, and has the other commands.
