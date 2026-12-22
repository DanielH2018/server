---
paths:
  - "k8s/roles/**/templates/**"
  - "k8s/roles/**/files/**"
---

# Where a k8s role's non-manifest config goes

A role's `builder.py` writes its manifests (ADR-0046), so `k8s/roles/<name>/templates/` holds no
manifest. App config a builder embeds with `payload(ctx, ...)` goes in **`templates/config/`**
(CouchDB's `local.ini`, HA's `secrets.yaml.j2`). A file it carries verbatim with
`role_file(...)` goes in `files/` (HA's `configuration.yaml`). A Dockerfile and a `*.sh.j2`
script can sit at the top of `templates/`. The `no-role-ships-a-manifest-template` census row
(`tests/repo/census_rows/test_census_rows_roles.py`) refuses any other YAML template there.

`docs/deploy/homelab-render.md`, *The file rules*, has the render contract every k8s role meets.

## Never print a secret value

A template, a script it ships or a Job it runs never echoes, logs or writes a secret's value to
stdout. A pod's output reaches Loki, and a render's output reaches the transcript.

## Removing a key from a Secret

Removing a key from a Secret a builder writes removes it live only when Flux owns the key. For a role
with a `k8s/services.yml` entry, Flux's server-side apply removes a key it
no longer applies, and it takes over every field manager whose name starts with `kubectl`. A key
that any other field manager holds stays live, so patch it out and verify.
`docs/deploy/flux-deploy-plane.md`, *What a takeover strips*, lists the managers Flux takes over.
