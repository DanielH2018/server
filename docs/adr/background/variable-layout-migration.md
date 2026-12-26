# Where Variables Live

Each variable lives beside the thing it describes. Facts about the whole estate, the cluster, all
hosts or one host each have their own file. A value that only one role or component reads stays in
its `defaults/main.yml`.
[Variables Live with What They Describe](../0042-each-variable-lives-with-what-it-describes.md)
holds the reasons, and `estate/CLAUDE.md` holds the rules for editing the files.

## Which file

| The variable describes | File | Examples |
|---|---|---|
| The estate | `estate/vars.yml` | `domain`, `tz`, `lan_subnet`, `host_python_version` |
| The cluster | `k8s/vars.yml` | `k3s_*`, `k8s_*`, the VIPs, the Zigbee ids, shared image pins |
| Every host | `hosts/vars.yml` | the `has_*` defaults, package lists |
| One host | `hosts/<host>/vars.yml` | that host's values |
| One role or component | its `defaults/main.yml` | |

`hosts/_example/vars.yml` is the template for a new host. Every directory under `hosts/` that holds
a `vars.yml` is a host, except one whose name starts with `_`.

No secret goes in any of these files. They are not encrypted.

## Which value wins

Later files override earlier ones.

| Render | Order |
|---|---|
| A host | component defaults, `estate`, `k8s`, `hosts`, `hosts/<host>` |
| A host package | component defaults, `estate`, `k8s`, `hosts` |
| A k8s role | role defaults, `estate`, `k8s` |

- **One key lives in one shared file.** Every render fails if two of `estate/vars.yml`,
  `k8s/vars.yml` and `hosts/vars.yml` declare the same key.
- **A k8s role names the host it reads**, as in `hosts[k8s_primary_node].render_gid`. A k8s render
  takes no host and does not read `hosts/vars.yml`.

## Read the files from Python

Call `lib.estate` (`scripts/lib/estate.py`), never a path. The
`inventory-files-are-read-through-lib-estate` row of
`scripts/tests/test_census_rows_test_modules.py` refuses a raw read and lists the modules that may
keep a path, each with its reason. A test that needs a path takes it from `lib.repo_paths`. A test
that edits a host's values copies the vars files with `render_guard.copy_host_files`, not the whole
`hosts/` tree.

Three readers run before PyYAML is installed or ship without `lib.estate`, so they read
`estate/vars.yml` directly: `hosts/bootstrap-host.sh`, `hosts/lib/builder_python.py` and the
bootstrap anchor. `host_python_version` therefore stays one line of the form
`host_python_version: "3.x.y"`.

## Traps when a variable moves

- **A clean render does not prove a move is safe.** A key that a template reads with a default
  changes the output with no error. Compare the rendered bytes, and run the whole test suite for a
  branch that the live render does not take.
- **A comment can render into a manifest.** Editing a comment in such a file restarts the workload.
- **An installed program reads the layout it was built with.** A host package installs after its
  merge. Land a reader that accepts both layouts before you move a file it reads.
- **A gate that lists paths can fail open.** `land_renovate_pr.py`, `cluster_pins.py`,
  `host_inputs.py` and the CI workflows each name the vars files. A new file that one of them does
  not name can land unattended, or build no host package.

## Why it works this way

- **2026-11-25.** The shared file of 86 keys split into the three files above, and all 612 cluster
  files rendered byte-identical. The split moved each key with its comment block, so every
  `DECIDED:` marker stayed beside its key.
- **The vars files need no approval to land**, except those under `hosts/`, which the approval floor
  lists. The Renovate lander refuses a change to any of them.
