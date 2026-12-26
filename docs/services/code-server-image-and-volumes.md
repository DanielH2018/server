# code-server Image and Storage

code-server is VS Code in the browser. It runs on daniel-box from an image this repo builds, with a
large claim for derived state and a small backed-up claim for your files. This page says how the
image reaches the node, what it holds and where data lives. `k8s/roles/code-server/CLAUDE.md` holds
the rules for editing the role.

## Why the image is pre-pulled

The pod pulls from GHCR, which can be slow: 0.2-0.5 MB/s on 2026-10-17 and 44-95 MB/s on 2026-10-24.
A claude-code CLI bump invalidates about 377 MB of layers, and a base-image bump about 851 MB. In a
slow week a pull takes roughly 20 to 50 minutes.

The Deployment is `Recreate`. The role sets `flux_prepull_timeout: 4500s`, so the render adds the
`code-server-prepull` Kustomization, and `code-server` depends on it. Its Job runs the Deployment's
GHCR ref under the Deployment's own node affinity. The rollout then pays only the container start,
and the Deployment keeps the default rollout budget. `docs/deploy/flux-deploy-plane.md`, *The
pre-pull Job*, has the mechanism.

The affinity is required (operator ruling, 2026-10-18), so the Job lands on daniel-box, where the pod
runs, and completes once the kubelet holds the image. A cordoned daniel-box leaves the pod
unschedulable instead of moving it to daniel-server.

## How the image, snapshot and rollout fit together

Both containers name `ghcr.io/danielh2018/code-server` at its content tag and pull it with
`imagePullPolicy: IfNotPresent`.

The role declares `k8s_autodeploy_snapshot_pvcs`, so the render adds the `code-server-snapshot`
Kustomization, and `code-server` depends on it. Its Job, `snapshot-code-server-<digest8>`, snapshots
`code-server-config` and `code-server-workspace` and must pass before `code-server` applies
(`docs/deploy/flux-deploy-plane.md`, *The snapshot Job*). The `code-server` Kustomization's `wait`
holds the rollout.

## The two claims

| Claim | Size | Holds | Backed up |
|---|---|---|---|
| `code-server-config` | 10 Gi | derived state | no (`no_backup_claims`) |
| `code-server-workspace` | `code_server_k8s_workspace_size`, 1 Gi | `workspace`, `.ssh`, `.config`, the git identity | weekly to B2 |

The workspace paths are mounted by subPath. A first-boot initContainer copies them across from the
config claim and does nothing afterwards. The config claim still persists everything across
restarts.

The git identity lives at `/config/.config/git/config`, not `~/.gitconfig`. A subPath mount of
`~/.gitconfig` would break `git config --global`, which writes a `.lock` file and renames it over the
target, and a rename onto a bind-mounted file fails with EBUSY.

**The config claim holds a stale extensions tree.** `/config/.local/share/code-server/extensions`
held 5.8 G on 2026-08-16, and the server never reads it: it runs with
`--extensions-dir /config/extensions` (637 M). `extensions.sh` passes that flag too, so the tree does
not grow, but nothing removes it. `du` accounted for about 6.7 G of the 10 Gi on 2026-08-16. The
claim also holds the Rust build output and the crate cache. Longhorn's `actualSize` reads higher
because it counts the snapshot chain, not filesystem usage.

## Every build input but apt is pinned

The base image is pinned by digest, each extension by version and sha256 in
`code_server_k8s_extensions` (`defaults/main.yml`, with the bump recipe), Node and Rust by official
tarballs with a checksum, and the pip and npm packages by exact version.
The apt packages are the exception: the build resolves them, so that security updates still arrive
(the `DECIDED:` marker in the Dockerfile).

Renovate has no datasource for a VS Code extension, so you bump those by hand. The base-image PR is
the natural moment. The exception is `Anthropic.claude-code`, which moves in the same PR as every
Renovate bump of the CLI. The `code-server build pins` group name says so.

## Why Rust has no `rustup`

The image installs `rustc`, `cargo`, `clippy`, `rustfmt` and `rust-src` from the standalone tarballs
into `/usr/local`, plus `gcc` and `libc6-dev` for the linker. A project's `rust-toolchain.toml`,
nightly and `rustup target add` do nothing here. The operator chose this over a pinned `rustup-init`
because it leaves no toolchain state that is writable at run time. The Dockerfile's step 3 records
the decision. A Rust bump arrives in the `code-server build pins` Renovate group and needs
`asset_pins.py --refresh rust-lang/rust` to finish both digests.

`CARGO_HOME=/config/.cargo` and `CARGO_TARGET_DIR=/config/.cargo-target` keep build output off the
1 Gi backed-up claim, where one `target/` reaches several GiB. Every project shares the one target
directory, so `cargo run` works as usual, but the binaries are under
`/config/.cargo-target/debug/`, not `./target/`.

The editor side is rust-analyzer, Even Better TOML and CodeLLDB. CodeLLDB is pinned to its GitHub
release, not Open VSX. Its defaults entry says why.

## Why the image cannot compile LaTeX

The image has no TeX, LaTeX Workshop or PDF viewer, which would add about 309 MiB for no other use.
`k8s/roles/texbrain/` compiles LaTeX in the browser with a WebAssembly pdfTeX. There is no local
fallback: texbrain needs its pod, a browser and a jsDelivr mirror for any package outside its bundled
TeX Live subset.
