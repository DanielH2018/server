"""bazarr's manifests: the Deployment and its caller fence."""

from renderer.builders import edge, servarr, workload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.homepage_tiles import netpol_callers

RUN = "bazarr-run"
TMP = "bazarr-tmp"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    entry = ctx["container_item"]
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        # baseline-ingress admits only traefik, prometheus and the two cni0 gateways, so
        # monitor-bridge needs this fence. Its callers are the entry's `netpol_from`, which
        # lists traefik too, so the fence states its whole caller set.
        "networkpolicy-bazarr.yaml": [
            edge.networkpolicy(ctx, entry["name"], entry["port"], netpol_callers(entry))
        ],
        "service.yaml": [edge.default_service(ctx)],
    }


def verify(_ctx: Context) -> dict[str, list[Manifest]]:
    """Keep `bazarr-verify` with no object, so its inventory prune deletes the gate Job.

    Without this function the Kustomization leaves the bundle, and its `deletionPolicy: Orphan`
    leaves the Job behind (docs/deploy/flux-deploy-plane.md, *Retiring a flux-owned service*).
    """
    return {"job.yaml": []}


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    ping = {"path": "/ping", "port": port, "httpHeaders": servarr.PROBE_HOST_HEADER}
    container = {
        "name": "bazarr",
        "image": workload.built_image(ctx, "bazarr"),
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        # The s6 privilege-drop set; no NET_BIND_SERVICE, since the port is above 1024.
        #
        # Read-only root: the init skips its PUID/PGID usermod, so the image bakes abc's ids
        # from the estate (templates/Dockerfile.j2). The media folders are mode 2755 and owned
        # by the estate uid, so abc must be that uid to write subtitles beside them.
        # DECIDED: a baked uid over LSIO's non-root mode (runAsUser plus a /run chowned to it).
        # Non-root mode would drop these five capabilities, but LSIO does not support it on a
        # read-only root.
        "securityContext": workload.hardened_security_context(
            add=["CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE"],
        ),
        "env": [
            # Still read: init-bazarr-config re-owns /config to abc on every start.
            *workload.lsio_env(ctx),
            {"name": "S6_READ_ONLY_ROOT", "value": "1"},
        ],
        "volumeMounts": [
            {"name": "bazarr-config", "mountPath": "/config"},
            # /data/media only: bazarr writes subtitles beside the media and never imports.
            {"name": "media", "mountPath": "/data/media", "subPath": "media"},
            {"name": RUN, "mountPath": "/run"},
            {"name": TMP, "mountPath": "/tmp"},
        ],
        "readinessProbe": {
            "httpGet": ping,
            "initialDelaySeconds": 15,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": ping,
            "initialDelaySeconds": 60,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["bazarr_k8s_cpu_limit"],
            mem_limit=ctx["bazarr_k8s_mem_limit"],
            cpu_request=ctx["bazarr_k8s_cpu_request"],
            mem_request=ctx["bazarr_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "bazarr", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # The config claim is ReadWriteOnce: a rolling update deadlocks waiting for a
            # volume the old pod has not released.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "bazarr"}},
            "template": {
                "metadata": {
                    "labels": {"app": "bazarr", "netpol-baseline": "enforced"}
                },
                "spec": {
                    # No fsGroup: the LSIO image chowns /config itself, and fsGroup would
                    # chown the whole media volume on every mount.
                    **workload.pod_shell("homelab-standard"),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "bazarr-config",
                            "persistentVolumeClaim": {
                                "claimName": ctx["bazarr_k8s_claim"]
                            },
                        },
                        {
                            "name": "media",
                            "persistentVolumeClaim": {
                                "claimName": ctx["bazarr_k8s_media_claim"]
                            },
                        },
                        # Memory because s6 expects a tmpfs at /run; it counts against the
                        # memory limit. kubelet makes it root-owned, which keeps the LSIO init
                        # out of its non-root mode.
                        {
                            "name": RUN,
                            "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"},
                        },
                        {"name": TMP, "emptyDir": {}},
                    ],
                },
            },
        },
    }
