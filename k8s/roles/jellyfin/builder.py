"""jellyfin's manifests, and the verify Job Flux runs in `jellyfin-verify`."""

from renderer.builders import edge, workload
from renderer.builders.payload import public_payload, role_scripts
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest8 import digest8
from renderer.renderer_lib.digest_job import JOB_RESOURCES, digest_job, verify_sa
from renderer.renderer_lib.snapshot import DATA_VERSION

# Each runs before Jellyfin starts, in this order: the sweep removes every plugin the
# installers after it do not write. Each script is `templates/config/<name>.py.j2`.
PLUGIN_INIT = (
    "sweep-unlisted-plugins",
    "install-ani-sync",
    "install-intro-skipper",
)
VERIFY_SA = "jellyfin-verify"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(
            ctx, rate_limit="rate-limit-login"
        ),
        "networkpolicy.yaml": [edge.egress(ctx, "jellyfin")],
        "service-lan.yaml": [lan_service(ctx)],
        "service.yaml": [edge.default_service(ctx)],
    }


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """The Job of `jellyfin-verify`, which Flux applies once `jellyfin` is Ready.

    The Job's spec carries a digest of jellyfin's Deployment, so every revision that rolls
    jellyfin renames the Job and Flux runs it again.
    """
    return {
        "job.yaml": verify_job(ctx, digest8([deployment(ctx)])),
        "rbac.yaml": [verify_sa(ctx, VERIFY_SA)],
    }


def _render_gid(ctx: Context) -> int:
    """The render group of the node's GPU device, which is `crw-rw---- root:render`."""
    return int(ctx["hosts"][ctx["k8s_primary_node"]]["render_gid"])


def plugin_init(ctx: Context, name: str) -> Manifest:
    """The init container `name`, which runs its plugin script as jellyfin's PUID.

    Python rather than alpine, because the releases are zips: alpine would need `apk add
    unzip` as root, and root here holds no DAC_OVERRIDE, so it could not write to `/config`.
    """
    return {
        "name": name,
        "image": ctx["k8s_python_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", "-c", public_payload(ctx, f"config/{name}.py.j2")],
        "securityContext": workload.hardened_security_context(
            non_root=True,
            run_as_user=int(ctx["puid"]),
            run_as_group=int(ctx["pgid"]),
        ),
        "volumeMounts": [{"name": "jellyfin-config", "mountPath": "/config"}],
        "resources": workload.container_resources(
            cpu_limit="500m", mem_limit="128Mi", cpu_request="10m", mem_request="32Mi"
        ),
    }


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    probe = {"httpGet": {"path": "/health", "port": port}, "timeoutSeconds": 5}
    container = {
        "name": "jellyfin",
        "image": ctx["jellyfin_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        # The s6 privilege-drop set, without FOWNER and DAC_OVERRIDE. KILL lets root's s6 signal
        # abc: without it the pod runs out its whole grace and is killed with its database open.
        "securityContext": workload.hardened_security_context(
            writable_root="read-only mode leaves abc at uid 911, which cannot write the uid 1000 config and cast photos",
            add=["CHOWN", "SETUID", "SETGID", "KILL"],
        ),
        "env": [
            *workload.lsio_env(ctx),
            {
                "name": "JELLYFIN_PublishedServerUrl",
                "value": ctx["jellyfin_k8s_published_url"],
            },
        ],
        "volumeMounts": [
            {"name": "jellyfin-config", "mountPath": "/config"},
            # Read-only caps the blast radius of the Authelia-less parser. subPath `media`,
            # not the root: the libraries are /data/tv and /data/movies.
            {
                "name": "media",
                "mountPath": "/data",
                "subPath": "media",
                "readOnly": True,
            },
            # The whole cache, off Longhorn: Longhorn backs up allocated blocks, so a
            # self-rewriting cache leaves freed blocks the weekly backup ships forever.
            # TranscodingTempPath is unset, so transcodes land here too.
            {"name": "jellyfin-cache", "mountPath": "/config/cache"},
            {
                "name": "media",
                "mountPath": "/config/data/metadata/People",
                "subPath": ctx["jellyfin_k8s_people_dir"],
            },
        ],
        # A readiness trip drops the Traefik router (404, not 503), and the 1s default
        # timeout trips on a busy server.
        "readinessProbe": {**probe, "initialDelaySeconds": 15, "periodSeconds": 10},
        # A slow or post-update boot runs a library scan and hardware init before /health answers.
        # DECIDED: no startupProbe; its case is a first-boot DOCKER_MODS install, which this image
        # does not run, and the liveness initialDelaySeconds covers the boot.
        "livenessProbe": {**probe, "initialDelaySeconds": 90, "periodSeconds": 30},
        "resources": workload.container_resources(
            cpu_limit=ctx["jellyfin_k8s_cpu_limit"],
            mem_limit=ctx["jellyfin_k8s_mem_limit"],
            cpu_request=ctx["jellyfin_k8s_cpu_request"],
            mem_request=ctx["jellyfin_k8s_mem_request"],
            extended=ctx["jellyfin_k8s_dri_resource"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": "jellyfin",
            "namespace": ctx["k8s_namespace"],
            "annotations": {
                DATA_VERSION: f"ani-sync {ctx['jellyfin_k8s_anisync_version']}, "
                f"intro-skipper {ctx['jellyfin_k8s_introskipper_version']}"
            },
        },
        "spec": {
            # The config PVC is RWO: a rolling update deadlocks
            # on a volume the old pod has not released.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "jellyfin"}},
            "template": {
                "metadata": {
                    "labels": {"app": "jellyfin", "netpol-baseline": "enforced"}
                },
                "spec": {
                    **workload.pod_shell("homelab-standard"),
                    # The jellyfin-prepull Job copies this required affinity.
                    # DECIDED: no nodeSelector; the bound media-data local PV's nodeAffinity
                    # pins this pod to daniel-box, where the AMD VAAPI device is.
                    **workload.node_affinity_required(ctx["k8s_primary_node"]),
                    "securityContext": {"supplementalGroups": [_render_gid(ctx)]},
                    "initContainers": [plugin_init(ctx, name) for name in PLUGIN_INIT],
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "jellyfin-config",
                            "persistentVolumeClaim": {
                                "claimName": ctx["jellyfin_k8s_claim"]
                            },
                        },
                        {
                            "name": "media",
                            "persistentVolumeClaim": {
                                "claimName": ctx["jellyfin_k8s_media_claim"]
                            },
                        },
                        # Past the limit the kubelet evicts this pod rather than fill the
                        # node's root filesystem.
                        {"name": "jellyfin-cache", "emptyDir": {"sizeLimit": "50Gi"}},
                    ],
                },
            },
        },
    }


def lan_service(ctx: Context) -> Manifest:
    """The MetalLB LoadBalancer on the fixed LAN address that TV and phone clients type in."""
    port = ctx["container_item"]["port"]
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {
            "name": "jellyfin-lan",
            "namespace": ctx["k8s_namespace"],
            # `spec.loadBalancerIP` is deprecated upstream.
            "annotations": {"metallb.io/loadBalancerIPs": ctx["jellyfin_k8s_lan_ip"]},
        },
        "spec": {
            "type": "LoadBalancer",
            # Local preserves the client address; safe because the pod runs on the only
            # node advertising this VIP.
            "externalTrafficPolicy": "Local",
            "selector": {"app": "jellyfin"},
            "allocateLoadBalancerNodePorts": False,
            "ports": [{"name": "http", "port": port, "targetPort": port}],
        },
    }


def verify_job(ctx: Context, deployment_digest8: str) -> list[Manifest]:
    """The Job that opens the GPU's render node and the library from a pod built like jellyfin's.

    It reads no API and execs into no pod, so its pod holds no token. The VAAPI encode and
    the tone-mapping check would need `pods/exec`, so the Job omits both.
    """
    gpu = {**JOB_RESOURCES["requests"], ctx["jellyfin_k8s_dri_resource"]: "1"}
    gpu_limit = {**JOB_RESOURCES["limits"], ctx["jellyfin_k8s_dri_resource"]: "1"}
    return digest_job(
        ctx,
        VERIFY_SA,
        role_scripts(ctx, "files/jellyfin_verify.py"),
        # A flaky check fails rather than passing on a retry.
        {"backoffLimit": 0, "activeDeadlineSeconds": 300},
        [
            {"name": "VERIFY_DEVICE", "value": "/dev/dri/renderD128"},
            {"name": "VERIFY_DATA", "value": "/data"},
            {"name": "JELLYFIN_DEPLOYMENT_DIGEST8", "value": deployment_digest8},
        ],
        # Jellyfin's PUID and render group: root would pass what jellyfin cannot open.
        pod_security={
            "runAsNonRoot": True,
            "runAsUser": int(ctx["puid"]),
            "runAsGroup": int(ctx["pgid"]),
            "supplementalGroups": [_render_gid(ctx)],
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        resources={"requests": gpu, "limits": gpu_limit},
        volumes=[
            (
                {
                    "name": "media",
                    "persistentVolumeClaim": {
                        "claimName": ctx["jellyfin_k8s_media_claim"],
                        "readOnly": True,
                    },
                },
                {
                    "name": "media",
                    "mountPath": "/data",
                    "subPath": "media",
                    "readOnly": True,
                },
            )
        ],
    )
