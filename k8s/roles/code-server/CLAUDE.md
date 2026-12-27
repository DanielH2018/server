# code-server — Browser-based VS Code

This role owns both the workload and the image it is built from
(`k8s/roles/code-server/templates/Dockerfile.j2` + `k8s/roles/code-server/files/extensions.sh`);
its `containers_list` entry is in `k8s/services.yml`.
`k8s/roles/code-server/docs/code-server-image-and-volumes.md` holds the measurements and
mechanics behind the rules below.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=code-server` gates the rollout
- **Image:** `ghcr.io/danielh2018/code-server` (built here)
- **Route:** `code-server.<domain>` · `code-server.local.<domain>`, Authelia two_factor
- **Claims:** `code-server-config` (no backup (listed in k3s_longhorn_nobackup_volumes)),
  `code-server-workspace` (weekly -> B2 (default target))
<!-- /generated_from -->

## Edit the image in `Dockerfile.j2` and `extensions.sh`, the workload in `k8s/roles/code-server/`

- Image: `templates/Dockerfile.j2`, `files/extensions.sh` · Workload: `k8s/roles/code-server/`

## `extensions.sh` deletes only `.vsctmp` leftovers; retire an extension by adding its id to `RETIRED_EXTS`

- Removing an extension from the image leaves it live on the config volume. Retiring one means
  adding its id to `RETIRED_EXTS` in that script, not just deleting it from the Dockerfile.
- Extensions are downloaded at build time (Open VSX + MS Marketplace) into `/opt/vsix`;
  `extensions.sh` installs them into `/config/extensions` on container start.
- **The editor deletes a replaced version itself**, by renaming its folder to `*.vsctmp` first.
  `extensions.sh` runs as root and the editor as abc, so the script ends by giving everything in
  `/config/extensions` the folder's own owner. Without that the delete fails with EACCES and each
  version stays on the volume. The script starts by deleting any `*.vsctmp` folder left there.

## Every build input is pinned, and a floating input is refused

- **Every build input is pinned**: the base image by digest, each extension by version + sha256
  in `code_server_k8s_extensions` (`defaults/main.yml`, with the bump recipe), Node and Rust by
  checksummed official tarballs, and the pip and npm packages by exact version.
  `tests/services/apps/test_code_server_build_is_pinned.py` and
  `tests/services/apps/test_pip_packages_are_pinned.py` refuse a floating input.
- Renovate has no datasource for a VS Code extension, so those bump by hand — the base-image PR
  is the natural moment. The exception is `Anthropic.claude-code`: it moves with every Renovate
  bump of the CLI, in the same PR, and the `code-server build pins` group name says so.

## Only the small claim is backed up; anything worth keeping goes under one of its four paths

- **`code-server-config`** (10 Gi) holds derived state and is in this role's `containers_list`
  entry's `no_backup_claims`, so in `k3s_longhorn_nobackup_volumes`. **`code-server-workspace`**
  (`code_server_k8s_workspace_size`) holds `workspace`, `.ssh`, `.config` and the git identity,
  mounted by subPath, and is what the weekly B2 tier backs up.
- **Anything new worth keeping must go under one of those four paths.** Dropping a file
  elsewhere in `/config` leaves it live but unbacked, which looks identical until a restore.
- **The git identity lives at `/config/.config/git/config`**, not `~/.gitconfig`. Mounting
  `~/.gitconfig` by subPath would break `git config --global`: a rename onto a bind-mounted file
  fails EBUSY.

## Rust is one pinned toolchain with no rustup; cargo writes only to the config volume

- The image installs rustc, cargo, clippy, rustfmt and rust-src from the standalone tarballs
  into `/usr/local`. A project's `rust-toolchain.toml`, nightly and `rustup target add` do
  nothing here. A Rust bump arrives in the `code-server build pins` Renovate group and needs
  `asset_pins.py --refresh rust-lang/rust` to finish both digests.
- **Cargo writes only to the config volume.** `CARGO_HOME=/config/.cargo` and
  `CARGO_TARGET_DIR=/config/.cargo-target`, so a project's build output never lands in
  `/config/workspace`, which is on the 1 Gi backed-up claim. The binaries are under
  `/config/.cargo-target/debug/`, not `./target/`.
  `tests/services/apps/test_code_server_build_is_pinned.py::test_cargo_writes_stay_off_the_backed_up_claim`
  refuses a cargo path under a backed-up mount.

## A failed revision that changes code-server holds `DEPLOY_HOLD`; the way out is the operator's revert runbook

- **Both claims are snapshotted before each revision applies.** The `code-server-snapshot` Job
  must pass before `code-server` applies (`docs/deploy/flux-deploy-plane.md`, *The snapshot
  Job*). It is the first live snapshot role, so it is also the first tag the stateful hold
  covers: a failed revision that changes code-server holds `DEPLOY_HOLD` without a reset, and
  the way out is the operator's revert runbook in `docs/recovery/drills/volume-snapshot-drills.md`.

## This image cannot compile LaTeX; `k8s/roles/texbrain/` owns compiling

- The image carries no TeX Live, `latexmk`, LaTeX Workshop or PDF viewer extension.
  There is no local fallback: texbrain needs the pod, a browser, and a jsDelivr mirror for any
  package outside its bundled TeX Live subset.

## The root filesystem is read-only; the image owns abc's uid, and packages install at build time

- **The container runs with `readOnlyRootFilesystem: true`.** The LSIO init detects the
  read-only root and skips every write outside `/config`, `/run` and `/tmp`. `/run` is a Memory
  emptyDir and `/tmp` a disk emptyDir. Any other path a new tool writes needs its own emptyDir.
- **abc's uid and gid are baked into the image** from the estate's `puid` and `pgid`, by step 0
  of `k8s/roles/code-server/templates/Dockerfile.j2`. On a read-only root the init skips its
  `usermod`, so the `PUID`/`PGID` env does not set them, and changing either in the estate
  takes an image rebuild.
  `tests/services/apps/test_arr_apps_run_read_only.py::test_the_deployment_runs_an_image_that_sets_abc_to_the_estate_ids`
  holds the image to the estate. The env stays, because `init-code-server` compares
  `/config/.profile`'s owner with `PUID` and chowns all of `/config` on a mismatch.
- **Packages install at build time only.** `pip install` into `/opt/venv`, `npm install -g`
  and `apt` all fail in the running pod. `sudo` cannot elevate either: `allowPrivilegeEscalation:
  false` sets `no_new_privs`, and the init skips the sudoers setup on a read-only root. A
  project's own `uv` or `npm` environment under `/config` still works.

## The pod has no `DOCKER_HOST`, so the in-IDE docker CLI and devcontainers do not work

- The operator ruled that the pod carries no docker plumbing: no docker proxy and no docker network.

## How Flux deploys it: the image, the password Secret and the pre-pull

- **Image:** built by the promote workflow's `images` job from `templates/Dockerfile.j2`,
  pushed to `ghcr.io/danielh2018/code-server:<content tag>`.
- **A package refresh that no pin moves is a hand PR that bumps a `rebuild_stamp` data key** in
  the context (`k8s/roles/image-builder/CLAUDE.md`). Because the image is built, there is no
  registry tag for Renovate to track. A merged change to a build
  input moves the content tag, the `images` job pushes it, and `promote` rolls the pod.
- **Host:** daniel-box (k3s), pinned by a required node affinity · **Port:** 8443
- `k8s_autodeploy: false` stops Renovate's automerge of a base-image or build-pin bump.
- **The password Secret substitutes from `homelab-cluster-vars`.** `code_server_password` is a
  `${<key>}` placeholder in the published render. Flux substitutes the value from the
  `homelab-cluster-vars` Secret. The Kustomization depends on `cluster-vars`, so a rotated
  value is live before code-server reconciles, and the restart checksum rolls the pod.
  `docs/deploy/secret-rotation.md`, *Rotating a value the cluster reads*, has the steps.
- **The new image is pulled before the old pod stops**, by the `code-server-prepull`
  Kustomization, so the editor is down only for the container start. A cordoned daniel-box
  leaves the pod unschedulable instead of moving it to daniel-server (operator ruling).
  `k8s/roles/code-server/docs/code-server-image-and-volumes.md`, *Why the image is pre-pulled*, has the pull timings and the mechanism.
- The image ref, the snapshot Kustomization and the rollout wait are in
  `k8s/roles/code-server/docs/code-server-image-and-volumes.md`, *How the image, snapshot and rollout fit
  together*.
