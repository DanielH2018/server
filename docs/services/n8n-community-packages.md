# n8n Community Packages

A community package adds nodes to n8n. n8n installs each one onto the `n8n-data` volume, so git
records none of them: a fresh volume starts with no packages, and the workflows that use them fail
when they run. `k8s/roles/n8n/CLAUDE.md` holds the rules for editing the role.

## What the operator needs to know

- **A package survives a pod restart, an image rebuild and a redeploy.** Restoring `n8n-data` from
  its Longhorn backup restores the packages with it. The credential-encryption key lives on the same
  volume (the role doc's *DR / encryption key* bullet).
- **Nothing in this repo records which packages are installed.** A fresh claim starts with none, and
  the workflows that used them break at run time, not at deploy time.
- **A package is installed against the running image's Node runtime.** A Node major bump in the
  role's base image can break a package with native dependencies while every manifest reads
  unchanged.

## How to list what is installed

The operator does this. A Claude session cannot: the read-only ServiceAccount may not
`kubectl exec`, so neither `ls ~/.n8n/nodes/node_modules` nor a query on the `installed_packages`
table in `database.sqlite` works. n8n also has its own owner login on top of Authelia, so
`GET /rest/community-packages` answers `{"status":"error","message":"Unauthorized"}` even with a
valid two_factor Authelia session (measured 2026-09-10).

- **The operator** signs in to n8n as the owner and opens **Settings → Community nodes**. The panel
  lists each package with its version, and it is also where you install and uninstall.
- **A session** can confirm that the feature is on, but not the contents. `GET /rest/settings` needs
  only the Authelia cookie (`authelia_session_k8s`, minted by
  `scripts/diagnostics/ui_login.py --two-factor`), and its answer carries `communityNodesEnabled`.
  Curl it with `--resolve <host>:443:<MetalLB ingress VIP>`, the same DNS pin that
  `scripts/lib/observability.py:k8s_endpoint` uses.

## The settings

`k8s/roles/n8n/builder.py` sets three variables:

| Variable | Value | n8n's default |
|---|---|---|
| `N8N_COMMUNITY_PACKAGES_ENABLED` | `true` | `true` |
| `N8N_UNVERIFIED_PACKAGES_ENABLED` | `true` | `false` |
| `N8N_REINSTALL_MISSING_PACKAGES` | `false` | `false` |

The defaults come from the source of n8n 3.7.6, the last two read on 2026-12-26. n8n describes the
second variable as allowing it to install and load packages it has not verified, so removing that
line can stop an installed package from loading. The builder gives the reason for each.
`N8N_COMMUNITY_PACKAGES_ALLOW_TOOL_USAGE` is not set, because the variable did not exist in 2.38.5.
Check these against the pinned version before you rely on them.

## Where a package lands

n8n npm-installs each package under `$N8N_USER_FOLDER/.n8n/nodes`. This repo does not set
`N8N_USER_FOLDER` for the app, so the path is `/home/node/.n8n/nodes`. That is inside the `n8n-data`
claim (`n8n_k8s_claim`), which the Deployment mounts at `/home/node/.n8n`. The `n8n-cache` emptyDir
covers only `/home/node/.n8n/.cache`. Installed packages therefore live on the volume, not in the
image.
