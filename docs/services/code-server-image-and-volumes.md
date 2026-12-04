# code-server — the image, the pre-pull and the volume record

The role's operating rules are `k8s/roles/code-server/CLAUDE.md`. This page holds the measurements, the incident and the mechanics behind them, kept off the file the inject hook loads on every touch of the role.

## Why the image is pre-pulled

The pod pulls from GHCR, which served both nodes at 0.2-0.5 MB/s on 2026-10-17 and at 44-95 MB/s on 2026-10-24 (#5654). A claude-code CLI bump invalidates about 377 MB of layers, and a base-image bump about 851 MB. In a slow week a pull takes roughly 20 to 50 minutes.

The Deployment is `Recreate`. The role sets `flux_prepull_timeout: 4500s` (#5525), so the render adds the `code-server-prepull` Kustomization, and `code-server` depends on it. Its Job runs the Deployment's GHCR ref under the Deployment's own node affinity.

The affinity is required (operator ruling 2026-10-18, #5547), so the Job always lands on daniel-box, the node the pod runs on, and completes once the kubelet holds the image. A cordoned daniel-box leaves the pod unschedulable instead of moving it to daniel-server.

The `Recreate` rollout then pays only the container start, not the 20-50 minute pull, and the Deployment keeps the default rollout budget. `docs/deploy/flux-deploy-plane.md`, *The pre-pull Job*, has the mechanism.

## How the image, snapshot and rollout fit together

The defaults name `<k8s_registry_pull_host>/code-server`. The renderer rewrites both refs to the GHCR one with `imagePullPolicy: IfNotPresent` (`scripts/renderer/renderer_lib/images.py:ghcr_refs`). The `code-server-snapshot` Job takes the pre-apply snapshot, and the Kustomization's `wait` holds the rollout.

The role declares `k8s_autodeploy_snapshot_pvcs`, so the render adds the `code-server-snapshot` Kustomization, and `code-server` depends on it. Its Job, `snapshot-code-server-<digest8>`, snapshots `code-server-config` and `code-server-workspace` and must pass before `code-server` applies (`docs/deploy/flux-deploy-plane.md`, *The snapshot Job*).

## How the build inputs came to be pinned

Every build input has been pinned since 2026-09-21 (#2149): the base image by digest, each extension by version and sha256 in `code_server_k8s_extensions` (`defaults/main.yml`, with the bump recipe), Node and Rust by official tarballs pinned to a checksum, and the pip and npm packages by exact version.

Renovate has no datasource for a VS Code extension, so those bump by hand. The base-image PR is the natural moment. The exception is `Anthropic.claude-code`, which moves with every Renovate bump of the CLI, in the same PR. The `code-server build pins` group name says so (#4584).

## Why Rust has no `rustup`

Since 2026-10-12 the image installs `rustc`, `cargo`, `clippy`, `rustfmt` and `rust-src` from the standalone tarballs into `/usr/local`, plus `gcc` and `libc6-dev` for the linker. A project's `rust-toolchain.toml`, nightly and `rustup target add` do nothing here.

The operator chose this over a pinned `rustup-init` for having no runtime-writable toolchain state. The Dockerfile's step 3 carries the decision. A Rust bump arrives in the `code-server build pins` Renovate group and needs `asset_pins.py --refresh rust-lang/rust` to finish both digests.

`CARGO_HOME=/config/.cargo` and `CARGO_TARGET_DIR=/config/.cargo-target`, so a project's build output never lands in `/config/workspace`. That path is on the 1 Gi backed-up claim, and one `target/` reaches several GiB. Every project shares the one target directory, so `cargo run` works as usual but the binaries are under `/config/.cargo-target/debug/`, not `./target/`.

The editor side is rust-analyzer, Even Better TOML and CodeLLDB. CodeLLDB is pinned to its GitHub release, not Open VSX. Its defaults entry says why.

## Why the image cannot compile LaTeX

TeX Live, `latexmk`, LaTeX Workshop and the PDF viewer extension were removed on 2026-08-27. That was 56 packages and about 309 MiB of the roughly 858 MiB installed, with no caller outside the TeX set.

`k8s/roles/texbrain/` owns compiling, in the browser via a WebAssembly pdfTeX. There is no local fallback: texbrain needs the pod, a browser, and a jsDelivr mirror for any package outside its bundled TeX Live subset.

## The two claims, split on 2026-08-16

`code-server-config` (10 Gi) holds derived state and is in this role's `containers_list` entry's `no_backup_claims`, so in `k3s_longhorn_nobackup_volumes`. `code-server-workspace` (`code_server_k8s_workspace_size`) holds `workspace`, `.ssh`, `.config` and the git identity, mounted by subPath, and is what the weekly B2 tier backs up.

A first-boot initContainer copies them across and is a no-op afterwards. Nothing was deleted: the config volume still persists everything across restarts, it just is not backed up.

The git identity lives at `/config/.config/git/config`, not `~/.gitconfig`, which the migration renames to `.gitconfig.pre-split`. Mounting `~/.gitconfig` by subPath would break `git config --global`: it writes a `.lock` and `rename()`s it over the target, and a rename onto a bind-mounted file fails EBUSY.

## The stale extensions tree on the config volume

`/config/.local/share/code-server/extensions` held 5.8 G on 2026-08-16, and the server never reads it. It runs with `--extensions-dir /config/extensions` (637 M).

The cause was found and fixed the same day. `extensions.sh` invoked the CLI without `--extensions-dir` from its first commit, so every install landed in code-server's default directory, and each image rebuild added another version of all seven without removing the last.

The fix stops the growth and does not remove what accumulated. `du` accounted for about 6.7 G of the 10 Gi volume on 2026-08-16, so the filesystem was around two-thirds full. Since 2026-10-12 the volume also holds the Rust build output and the crate cache.

Longhorn's `actualSize` reads about 96% because it counts the snapshot chain, not filesystem usage.
