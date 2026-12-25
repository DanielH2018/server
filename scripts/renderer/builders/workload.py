"""The pod and container shapes every long-running workload shares.

Each function returns the fields of one shape, and a builder spreads them into the object it
writes.
"""

import re
from collections.abc import Mapping, Sequence

from renderer.builders.role import Context, Manifest


def built_image(ctx: Context, name: str) -> str:
    """The ref of an image this role builds or uses, on GHCR at its content tag.

    Args:
        ctx: The role's render context.
        name: The `image_builder_name` of an entry in the `image_builder_builds` of the role,
            or of a role its `image_builder_uses` names.

    Raises:
        KeyError: The role neither builds nor uses such an image.
    """
    return f"{ctx['k8s_ghcr_pull_host']}/{name}:{ctx['k8s_built_image_tags'][name]}"


def restart_in_place(name: str, start: str) -> str:
    """The shell script that runs a sidecar's process, and runs it again 30s after each exit.

    A container that is not Running is not Ready, with or without a readinessProbe, and one such
    container takes the whole pod out of its Service. With this script as the container's
    command, a process that keeps failing leaves the container Running. The container's restart
    count then stays at 0, so the sidecar needs an alert that reads something else, such as
    `up`. It also needs to carry no livenessProbe on the process, because that would restart the
    container for the same failure.

    An OOM kill still ends the container: the kubelet has the kernel kill every process in it.

    Args:
        name: What the log line calls the process.
        start: The command that starts it. The script's own arguments are its `"$@"`.
    """
    # `$x` and never `${x}`: Flux substitutes the braced form.
    #
    # The trap is what ends the container: a shell that is PID 1 ignores a TERM it does not
    # handle, and each Recreate roll would then wait out the grace period with the app down. It
    # reads `$!`, because a TERM can land before a variable holding the new process's ID is
    # assigned.
    return f"""\
trap 'kill $! 2>/dev/null; wait $!; exit 0' TERM INT
while true; do
  {start} &
  wait $!
  echo "{name} exited $?, starting it again in 30s" >&2
  sleep 30 &
  wait $!
done
"""


def spec_shell(
    strategy: str, max_surge: int | None = None, max_unavailable: int | None = None
) -> Manifest:
    """The Deployment `spec` fields every Deployment carries.

    Args:
        strategy: `Recreate` or `RollingUpdate`. It has no default, because `Recreate` is a
            gap on every deploy and `RollingUpdate` runs two pods against one volume.
        max_surge: A `RollingUpdate`'s `maxSurge`. None leaves Kubernetes' default.
        max_unavailable: A `RollingUpdate`'s `maxUnavailable`. None leaves the default.
    """
    rolling = {
        **({"maxSurge": max_surge} if max_surge is not None else {}),
        **({"maxUnavailable": max_unavailable} if max_unavailable is not None else {}),
    }
    # Rollbacks are `git revert` and a deploy, so a deeper ReplicaSet history buys nothing.
    return {
        "revisionHistoryLimit": 3,
        "strategy": {
            "type": strategy,
            **({"rollingUpdate": rolling} if rolling else {}),
        },
    }


def pod_shell(
    priority_class: str,
    service_account: str | None = None,
    automount: bool | None = None,
    run_as_user: int | None = None,
    run_as_group: int | None = None,
    fs_group: int | None = None,
    non_root: bool = False,
) -> Manifest:
    """The pod `spec` fields every long-running pod carries.

    Args:
        priority_class: A homelab tier of cluster-base's PriorityClasses. It has no default,
            because an omitted class is priority 0, below `homelab-best-effort`.
        service_account: The pod's ServiceAccount. None runs the pod as the namespace's
            `default` account with no token mounted.
        automount: The pod's `automountServiceAccountToken`, for a pod with a
            `service_account`. None leaves the key to the account's own setting.
        run_as_user: The pod-level `runAsUser`. A key not given is omitted, never defaulted.
        run_as_group: The pod-level `runAsGroup`.
        fs_group: The pod-level `fsGroup`, written with `fsGroupChangePolicy:
            OnRootMismatch` so the kubelet skips the recursive chown of a volume whose root
            already carries the group.
        non_root: Write the pod-level `runAsNonRoot: true`.
    """
    security: Manifest = {}
    if non_root:
        security["runAsNonRoot"] = True
    if run_as_user is not None:
        security["runAsUser"] = run_as_user
    if run_as_group is not None:
        security["runAsGroup"] = run_as_group
    if fs_group is not None:
        security["fsGroup"] = fs_group
        security["fsGroupChangePolicy"] = "OnRootMismatch"
    token: Manifest = {}
    if automount is not None:
        token["automountServiceAccountToken"] = automount
    elif service_account is None:
        token["automountServiceAccountToken"] = False
    return {
        # Service-link env vars collide with an app that reads `<NAME>_*` as configuration.
        "enableServiceLinks": False,
        "priorityClassName": priority_class,
        **({"serviceAccountName": service_account} if service_account else {}),
        **token,
        **({"securityContext": security} if security else {}),
    }


def root_filesystem(writable_root: str | None = None) -> Manifest:
    """A container's `readOnlyRootFilesystem` key, written either way.

    The key is never omitted, so a rendered container without it was built by hand, and
    `readOnlyRootFilesystem: false` only ever renders beside a stated reason.

    Args:
        writable_root: Why the container needs a writable root filesystem, as a phrase of
            two or more words. None writes `readOnlyRootFilesystem: true`.

    Raises:
        ValueError: `writable_root` is not a phrase.
    """
    if writable_root is not None and not re.search("[a-z]+ [a-z]", writable_root):
        raise ValueError("writable_root takes the reason, as two or more words")
    return {"readOnlyRootFilesystem": writable_root is None}


def hardened_security_context(
    writable_root: str | None = None,
    non_root: bool = False,
    run_as_user: int | None = None,
    run_as_group: int | None = None,
    add: Sequence[str] = (),
) -> Manifest:
    """A container `securityContext` with every capability dropped and no escalation.

    A key not asked for is omitted, never defaulted: an absent `runAsNonRoot` and an explicit
    false are different admission outcomes.

    Args:
        writable_root: Why the container needs a writable root filesystem, as
            `root_filesystem` takes it.
        non_root: Write `runAsNonRoot: true`.
        run_as_user: The container's `runAsUser`. Never 0: a root container writes its
            block out in full, beside the reason it reaches for root.
        run_as_group: The container's `runAsGroup`.
        add: The capabilities the container gets back after the drop.

    Raises:
        ValueError: `writable_root` is not a phrase, or `run_as_user` is 0.
    """
    if run_as_user == 0:
        raise ValueError("a root container writes its securityContext out in full")
    return {
        "allowPrivilegeEscalation": False,
        **root_filesystem(writable_root),
        **({"runAsNonRoot": True} if non_root else {}),
        **({"runAsUser": run_as_user} if run_as_user is not None else {}),
        **({"runAsGroup": run_as_group} if run_as_group is not None else {}),
        "capabilities": {**({"add": list(add)} if add else {}), "drop": ["ALL"]},
    }


def go_heap_cap(mem_limit_mib: int) -> Manifest:
    """The `env` entry that caps a Go container's heap at three quarters of its memory limit.

    Go grows the heap to twice what is live before it collects, and it does not read the
    container's limit. The other quarter is for memory the runtime does not count.
    """
    return {"name": "GOMEMLIMIT", "value": f"{mem_limit_mib * 3 // 4}MiB"}


def container_resources(
    cpu_limit: object,
    mem_limit: object,
    cpu_request: object,
    mem_request: object,
    extended: str | None = None,
) -> Manifest:
    """A container's `resources`, each quantity written as a string.

    Limits and requests go together: a request with no limit takes the namespace default,
    and admission refuses the pod when the request is the higher of the two.

    Args:
        cpu_limit: The CPU limit.
        mem_limit: The memory limit.
        cpu_request: The CPU request.
        mem_request: The memory request.
        extended: An extended resource's name, such as a device plugin's, requested and
            limited at 1. One argument writes both, because Kubernetes refuses an extended
            resource whose request and limit differ.
    """
    device = {extended: 1} if extended else {}
    return {
        "limits": {"cpu": str(cpu_limit), "memory": str(mem_limit), **device},
        "requests": {"cpu": str(cpu_request), "memory": str(mem_request), **device},
    }


def node_affinity_preference(*hostnames: str) -> Manifest:
    """The pod `affinity` that prefers the nodes `hostnames` and still schedules without them.

    A preference, not a `nodeSelector`: the pod moves to another node while they are down.
    Two or more names weigh the same.
    """
    return {
        "affinity": {
            "nodeAffinity": {
                "preferredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "weight": 100,
                        "preference": {
                            "matchExpressions": [
                                {
                                    "key": "kubernetes.io/hostname",
                                    "operator": "In",
                                    "values": list(hostnames),
                                }
                            ]
                        },
                    }
                ]
            }
        }
    }


def node_affinity_required(hostname: str) -> Manifest:
    """The pod `affinity` that pins a pod to the node `hostname`.

    A cordoned or full node leaves the pod unschedulable. A pre-pull Job copies the block,
    so it pulls the image onto the node the pod runs on.
    """
    expression = {
        "key": "kubernetes.io/hostname",
        "operator": "In",
        "values": [hostname],
    }
    return {
        "affinity": {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [{"matchExpressions": [expression]}]
                }
            }
        }
    }


def lsio_env(ctx: Context) -> list[Manifest]:
    """The `PUID`, `PGID` and `TZ` env every linuxserver.io image reads, from the estate."""
    return [
        {"name": "PUID", "value": str(ctx["puid"])},
        {"name": "PGID", "value": str(ctx["pgid"])},
        {"name": "TZ", "value": ctx["tz"]},
    ]


def relocate_dir_init(
    ctx: Context,
    name: str,
    image: str,
    config_volume: str,
    src: str,
    media_volume: str,
    dest: str,
) -> Manifest:
    """An init container that moves `src` off a backed-up config claim onto `media-data`.

    Re-fetchable bulk on a config claim, such as album covers, costs B2 storage in every
    retained backup, and Longhorn never backs up `media-data`. The first start copies `src`
    into `<media root>/<dest>` and deletes `src`; a later start finds it empty and copies
    nothing. A copy that fails part-way exits non-zero before the delete, so the next start
    retries and loses nothing. The app's container mounts `dest` as a `subPath` over `src`.

    The whole media volume is mounted rather than a `subPath`, because the kubelet creates a
    missing `subPath` directory as root, which `puid` could not write.

    Args:
        ctx: The role's render context. The container runs as its `puid:pgid`, which owns
            the `media-data` root.
        name: The init container's name.
        image: Any pinned image with `sh` and coreutils.
        config_volume: The pod volume holding the config claim, mounted at `/config`.
        src: The directory to move, an absolute path under `/config`.
        media_volume: The pod volume holding `media-data`, mounted whole at `/media-root`.
        dest: The directory under the `media-data` root that receives `src`.
    """
    script = (
        f'src="{src}"\n'
        f'dest="/media-root/{dest}"\n'
        'mkdir -p "$dest"\n'
        'if [ -d "$src" ] && [ -n "$(ls -A "$src")" ]; then\n'
        '  echo "moving $src to $dest"\n'
        '  cp -a "$src"/. "$dest"/\n'
        '  rm -rf "$src"\n'
        "fi\n"
    )
    return {
        "name": name,
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "command": ["sh", "-ceu", script],
        "securityContext": hardened_security_context(
            non_root=True, run_as_user=int(ctx["puid"]), run_as_group=int(ctx["pgid"])
        ),
        "volumeMounts": [
            {"name": config_volume, "mountPath": "/config"},
            {"name": media_volume, "mountPath": "/media-root"},
        ],
        "resources": container_resources(
            cpu_limit="500m", mem_limit="64Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }


# Takes (image path, volume) pairs as its arguments.
_SEED_SCRIPT = 'while [ "$#" -gt 0 ]; do cp -R "$1/." "/seed/$2/"; shift 2; done'


def seed_from_image_init(
    ctx: Context, name: str, image: str, seeded: Mapping[str, str]
) -> Manifest:
    """An init container that copies image trees into the emptyDirs that replace them.

    A container on a read-only root still writes into a few trees of its image. Each such
    tree becomes an emptyDir mounted over its path, and this container fills each emptyDir
    from the image first, so the files and directories the app expects are still there.

    It runs as the estate uid: an emptyDir is world-writable, so every tree it copies must be
    world-readable in the image. The app's own init can then chown the copies.

    Args:
        ctx: The role's render context, for `puid` and `pgid`.
        name: The init container's name.
        image: The app's image, which holds the trees.
        seeded: Each emptyDir volume's name, mapped to the image path it replaces.
    """
    trees = [arg for volume, path in seeded.items() for arg in (path, volume)]
    return {
        "name": name,
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "command": ["/bin/sh", "-ceu", _SEED_SCRIPT, "seed", *trees],
        "securityContext": hardened_security_context(
            non_root=True, run_as_user=int(ctx["puid"]), run_as_group=int(ctx["pgid"])
        ),
        "volumeMounts": [
            {"name": volume, "mountPath": f"/seed/{volume}"} for volume in seeded
        ],
        "resources": container_resources(
            cpu_limit="250m", mem_limit="64Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }


def secret_env(name: str, secret: str, key: str) -> Manifest:
    """The env entry `name`, read from `key` of the Secret `secret`.

    The pod spec then carries a reference, so `kubectl describe pod` never shows the value.
    """
    return {"name": name, "valueFrom": {"secretKeyRef": {"name": secret, "key": key}}}
