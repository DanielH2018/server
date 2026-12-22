---
id: "0028"
title: The cluster render supports a closed Jinja subset
status: Accepted
date: 2026-11-06
governs:
  - "scripts/renderer/renderer_lib/dialect.py#a closed list, read by the refusal and the census"
---

# ADR-0028: The cluster render supports a closed Jinja subset

## Status

Accepted.

## Context

`homelab-render` rebuilds Ansible's variable precedence, a `hosts` map and `include_role` vars, and
it reuses ansible-core's filters. R4.7 deletes the k8s play, and with it the Ansible render that
`shadow_diff.py compare` reads. R4.8 reimplements the filters, and H7 removes ansible-core, which
removes the filters' parity oracle. Nothing but the code would then define the Jinja the renderer accepts,
and a change to that code could move a rendered byte with no check to say which behaviour was
intended.

## Decision

The cluster render accepts the constructs and the variable semantics below, and nothing else.
Since ADR-0046's builders took the manifests ([#11187](https://github.com/DanielH2018/server/issues/11187)), the subset governs the text payloads a
builder embeds and the role defaults' expressions; no cluster manifest is a Jinja template.
`scripts/renderer/renderer_lib/dialect.py` holds the list. `renderer_env` refuses any other
filter, test or lookup with an error that names it, and a census holds every template and variable
value of the k8s roles to the list. Each construct has a fixture and an expected output as a
literal. The PR that added them checked each literal once against ansible-core, so the literals
outlive H7.

### Filters

| Filter | Source | Note |
|---|---|---|
| `authelia_claude_rules` | `scripts/renderer/template_filters/` | See the spec case. |
| `authelia_service_rules` | `scripts/renderer/template_filters/` | See the spec case. |
| `basename` | `jinja_filters.py` | See the spec case. |
| `bool` | `jinja_filters.py` | `'false'`, `'no'`, `'0'` and `0` read False. Not Python's `bool()`. |
| `capitalize` | Jinja | See the spec case. |
| `combine` | `jinja_filters.py` | See the spec case. |
| `default` | Jinja | `default(x, true)` also replaces a falsy value. |
| `dictsort` | Jinja | See the spec case. |
| `entry_names` | `scripts/renderer/template_filters/` | See the spec case. |
| `entry_port` | `scripts/renderer/template_filters/` | See the spec case. |
| `first` | Jinja | See the spec case. |
| `format` | Jinja | See the spec case. |
| `from_yaml` | `jinja_filters.py` | See the spec case. |
| `from_yaml_all` | `jinja_filters.py` | Every document as a list; an empty document reads as `null`. |
| `grafana_deploy_annotated` | `scripts/renderer/template_filters/` | See the spec case. |
| `hash` | `jinja_filters.py` | Takes the algorithm's name, such as `sha256`. |
| `homepage_href` | `scripts/renderer/template_filters/` | See the spec case. |
| `homepage_widget_url` | `scripts/renderer/template_filters/` | See the spec case. |
| `in_service_tier` | `scripts/renderer/template_filters/` | See the spec case. |
| `indent` | Jinja | See the spec case. |
| `ingress_probe_targets` | `scripts/renderer/template_filters/` | See the spec case. |
| `int` | Jinja | See the spec case. |
| `join` | Jinja | See the spec case. |
| `lan_hostnames` | `scripts/renderer/template_filters/` | See the spec case. |
| `length` | Jinja | See the spec case. |
| `list` | Jinja | See the spec case. |
| `longhorn_backup_name` | `scripts/renderer/template_filters/` | See the spec case. |
| `longhorn_nobackup_claims` | `scripts/renderer/template_filters/` | See the spec case. |
| `longhorn_r2_claims` | `scripts/renderer/template_filters/` | See the spec case. |
| `longhorn_weekly_claims` | `scripts/renderer/template_filters/` | See the spec case. |
| `lower` | Jinja | See the spec case. |
| `map` | Jinja | See the spec case. |
| `max` | Jinja | See the spec case. |
| `metrics_port` | `scripts/renderer/template_filters/` | See the spec case. |
| `min` | Jinja | See the spec case. |
| `netpol_caller_fences` | `scripts/renderer/template_filters/` | See the spec case. |
| `netpol_callers` | `scripts/renderer/template_filters/` | See the spec case. |
| `published_ports` | `scripts/renderer/template_filters/` | See the spec case. |
| `reject` | Jinja | See the spec case. |
| `replace` | Jinja | See the spec case. |
| `reverse` | Jinja | See the spec case. |
| `scrape_jobs` | `scripts/renderer/template_filters/` | See the spec case. |
| `selectattr` | Jinja | See the spec case. |
| `sort` | Jinja | See the spec case. |
| `string` | Jinja | See the spec case. |
| `tier_priority_class` | `scripts/renderer/template_filters/` | See the spec case. |
| `to_json` | `jinja_filters.py` | Keeps key order and escapes non-ASCII to `\uXXXX`. No `<` escape, unlike `tojson`. |
| `tojson` | Jinja | Sorts keys and escapes `<`, `>`, `&` and `'` for HTML. |
| `trim` | Jinja | See the spec case. |
| `unique` | Jinja | See the spec case. |
| `upper` | Jinja | See the spec case. |
| `urlencode` | Jinja | See the spec case. |
| `weekly_backup_group` | `scripts/renderer/template_filters/` | See the spec case. |

### Tests

A test named as an argument of `select`, `reject`, `selectattr` or `rejectattr` counts as a use,
as a filter named as an argument of `map` does.

| Test | Note |
|---|---|
| `defined` | Jinja. True when a layer supplies the name. |
| `equalto` | Jinja. Used by name in `selectattr`. |
| `in` | Jinja. Used by name in `selectattr`. |
| `none` | Jinja. |
| `search` | `jinja_filters.py`. A regex search anywhere in the value. |

### Lookups

| Lookup | Note |
|---|---|
| `file` | Reads a path. Strips trailing whitespace unless `rstrip=False`. |
| `vars` | Reads a variable named at render time. |

A payload reads another template through its builder, never through a lookup: `template` left
the list with the manifest templates that embedded payloads
([#11187](https://github.com/DanielH2018/server/issues/11187)).

### Variable semantics

The layers, weakest first:

1. Role defaults.
1. `group_vars/all.yml`.
1. The host's `host_vars` file.
1. The stub file's or placeholder mode's values, as `-e @FILE` extra vars do.

**Amended 2026-11-19 (#8981):** the five render keys `INCLUDE_KEYS` named lost their
own rank between `host_vars` and the stub file. Ansible gave them that rank as include vars,
and no inventory file sets one, so they now resolve as the role defaults they are. A render
key that does not resolve still fails the render.

**Amended 2026-12-21 (#12773):** the render keys are gone. A role's builder states what they
held (`docs/deploy/homelab-render.md`, *A role's builder*).

**Amended 2026-11-25 (ADR-0042):** a k8s render merges no `host_vars` file, so the third layer
is gone. `hosts` also carries `render_gid` and `claude_code_triage_enabled`.

A value resolves after the layers merge, so a default that names a variable reads the winning
layer's value.

`hosts` holds one entry per `host_vars` file, with that host's literal `server_ip`,
`compose_services`, `claude_agent_ssh_login_enabled` and `ssh_host_ed25519_key`. `services` holds every entry of
`k8s/services.yml`.

An undefined variable fails the render and the error names it. `default` is the way to read a
name that may be absent.

### Where the subset differs from Ansible

Each of these fails the render or changes nothing the tree holds, so a template cannot rely on the
Ansible behaviour.

- `hosts[<host>]` holds no `group_vars` key and no other host_vars key, where Ansible's
  `hostvars` holds every variable. Reading one fails the render.
- An include var does not reach a template. The renderer takes no value from a role's `tasks/`.
  Ansible's does.

## Consequences

A template that needs a new filter costs a PR with three edits: the literal, this table and a spec
case. That cost is the intended one, because R4.8 has to reimplement each ansible-core entry.

The refusal binds `renderer_env`, which the cluster render and its build contexts use.
`strict_env`, which host and package modes render through, has every registered filter, and
`resolve_vars` resolves variable values in its own environment, so the render refuses none of
them. The census covers them instead: role defaults and inventory values. H3 owns the host templates' subset.

The list holds filters no template names, because the expressions in role defaults use them:
`combine` and `map` for observability's rollouts, and `reject` and the Longhorn claim filters. A
later PR may drop what nothing reads.

The removed filters are those the tree stopped using before this record, such as `to_uuid`, and
`register_ansible_filters` still registers them for the render guards. R4.8 reimplements only what
this list names.

## Governs

- `scripts/renderer/renderer_lib/dialect.py#a closed list, read by the refusal and the census`:
  the literal sets.
- `scripts/renderer/tests/manifests/test_renderer_dialect.py` holds the literals, the census and this
  record's tables.
