---
id: "0028"
title: A Limited Jinja for Templates
status: Accepted
date: 2026-11-06
governs:
  - "scripts/renderer/renderer_lib/dialect.py#a closed list, read by the refusal and the census"
---

# A Limited Jinja for Templates

The renderer accepts a closed list of Jinja filters, tests and lookups, and a fixed order of
variable layers. It refuses everything else. This is in force today, for the text files that
builders embed and for role defaults.

## Status

Accepted on 2026-11-06. [Python Builds the Cluster
Manifests](0046-python-builders-render-the-cluster-manifests.md) and [Variables Live with What They
Describe](0042-each-variable-lives-with-what-it-describes.md) changed part of it.

## Context

`homelab-render` grew up rebuilding Ansible's variable precedence and reusing ansible-core's
filters. Once Ansible left the repo, nothing but the code would define the Jinja the renderer
accepts. A change to that code could move a rendered byte with no check to say which behaviour was
intended.

## Decision

The cluster render accepts the constructs and the variable semantics below, and nothing else. No
cluster manifest is a Jinja template, because Python builders write them. The subset governs the
text files a builder embeds and the expressions in role defaults.
`scripts/renderer/renderer_lib/dialect.py` holds the list. `renderer_env` refuses any other filter,
test or lookup with an error that names it, and a census holds every template and variable value of
the k8s roles to the list. Each construct has a fixture and an expected output as a literal. Each
literal was checked once against ansible-core.

### Filters

| Filter | Source | Note |
|---|---|---|
| `authelia_service_rules` | `scripts/renderer/template_filters/` | See the spec case. |
| `basename` | `jinja_filters.py` | See the spec case. |
| `bool` | `jinja_filters.py` | `'false'`, `'no'`, `'0'` and `0` read False. Not Python's `bool()`. |
| `capitalize` | Jinja | See the spec case. |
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

A test named as an argument of `select`, `reject`, `selectattr` or `rejectattr` counts as a use, as
a filter named as an argument of `map` does.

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

A payload reads another template through its builder, never through a lookup: `template` left the
list with the manifest templates that embedded payloads.

### Variable semantics

The layers, weakest first:

1. Role defaults.
1. `estate/vars.yml`.
1. `k8s/vars.yml`.
1. The stub file's or placeholder mode's values, as `-e @FILE` extra vars do.

A k8s render reads no host's vars file. It reads a host's value through `hosts`. A role's builder
states the values that once came from include vars (`docs/deploy/homelab-render.md`, *A role's
builder*).

A value resolves after the layers merge, so a default that names a variable reads the winning
layer's value.

`hosts` holds one entry per host, with the literal values of the keys that
`scripts/lib/render_context.py:_HOSTS_KEYS` lists, such as `server_ip` and `render_gid`. A value
that holds Jinja is left out. `services` holds every entry of `k8s/services.yml`.

An undefined variable fails the render and the error names it. `default` is the way to read a name
that may be absent.

### Where the subset differs from Ansible

Each of these fails the render or changes nothing the tree holds, so a template cannot rely on the
Ansible behaviour.

- `hosts[<host>]` holds no shared key and no other host key, where Ansible's `hostvars` holds every
  variable. Reading one fails the render.
- An include var does not reach a template. The renderer takes no value from a role's `tasks/`.
  Ansible's does.

## Consequences

A template that needs a new filter costs a PR with three edits: the literal, this table and a spec
case. That cost is intended.

The refusal binds `renderer_env`, which the cluster render and its build contexts use. `strict_env`,
which host and package modes render through, has every registered filter, and `resolve_vars`
resolves variable values in its own environment, so the render refuses none of them. The census
covers them instead: role defaults and vars-file values.

The list holds filters no template names, because the expressions in role defaults use them:
`reject` and the Longhorn claim filters among them. A later PR may drop what nothing reads.

The removed filters are those the tree stopped using before this record, such as `to_uuid`, and
`register_ansible_filters` still registers them for the render guards.

## Governs

- `scripts/renderer/renderer_lib/dialect.py#a closed list, read by the refusal and the census`:
  the literal sets.
- `scripts/renderer/tests/manifests/test_renderer_dialect.py` holds the literals, the census and this
  record's tables.
