"""navidrome's manifests: a Deployment, its Service and outbound policy, and its live routes."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    """navidrome's files, with `ingressroute.yaml` only while it has a pod.

    Traefik logs `no servers found` every ~20s for a route whose EndpointSlice is empty, so
    a parked navidrome writes no route, and the armed prune deletes the live one. Parked,
    the module needs `OMITTED_DEFAULTS = ["ingressroute.yaml"]` too, or the render refuses a
    route its entry's `hostname` earns.
    """
    files = {
        "deployment.yaml": [deployment(ctx)],
        "networkpolicy.yaml": [edge.internet_only_egress(ctx, "navidrome")],
        "service.yaml": [edge.default_service(ctx)],
    }
    if int(ctx["navidrome_k8s_replicas"]) > 0:
        files["ingressroute.yaml"] = edge.default_ingressroutes(ctx)
    return files


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    uid = ctx["navidrome_k8s_uid"]
    music = ctx["navidrome_k8s_music_dir"]
    container = {
        "name": "navidrome",
        "image": ctx["navidrome_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        "securityContext": workload.hardened_security_context(non_root=True),
        "env": [
            {"name": "ND_MUSICFOLDER", "value": music},
            {"name": "ND_DATAFOLDER", "value": "/data"},
            # Off the Longhorn claim: the artwork and transcoding caches evict and rewrite
            # themselves, and every rewritten block ships in the weekly B2 backup.
            {"name": "ND_CACHEFOLDER", "value": "/cache"},
            {"name": "ND_PORT", "value": str(port)},
            # The same switch enables the insights collector and the Last.fm agent, so both
            # are off below.
            {"name": "ND_ENABLEEXTERNALSERVICES", "value": "true"},
            {"name": "ND_ENABLEINSIGHTSCOLLECTOR", "value": "false"},
            {"name": "ND_LASTFM_ENABLED", "value": "false"},
            # No password: the fence admits only traefik and prometheus, and the route keeps
            # the path behind Authelia.
            {"name": "ND_PROMETHEUS_ENABLED", "value": "true"},
            {"name": "TZ", "value": ctx["tz"]},
        ],
        "volumeMounts": [
            {"name": "navidrome-data", "mountPath": "/data"},
            # The music subPath only: the volume root would point the scanner at the video
            # library.
            {
                "name": "media",
                "mountPath": music,
                "subPath": ctx["navidrome_k8s_media_subpath"],
                "readOnly": True,
            },
            # readOnlyRootFilesystem is on, and the transcoder writes its scratch files here.
            {"name": "navidrome-tmp", "mountPath": "/tmp"},
            {"name": "navidrome-cache", "mountPath": "/cache"},
        ],
        "readinessProbe": {
            "httpGet": {"path": "/ping", "port": port},
            "initialDelaySeconds": 10,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": {"path": "/ping", "port": port},
            "initialDelaySeconds": 30,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["navidrome_k8s_cpu_limit"],
            mem_limit=ctx["navidrome_k8s_mem_limit"],
            cpu_request=ctx["navidrome_k8s_cpu_request"],
            mem_request=ctx["navidrome_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "navidrome", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # An RWO volume deadlocks a rolling update, and sqlite wants one writer.
            **workload.spec_shell("Recreate"),
            "replicas": int(ctx["navidrome_k8s_replicas"]),
            "selector": {"matchLabels": {"app": "navidrome"}},
            "template": {
                "metadata": {
                    "labels": {"app": "navidrome", "netpol-baseline": "enforced"}
                },
                "spec": {
                    # Longhorn hands back a root-owned filesystem; without fsGroup the
                    # process cannot create its sqlite index.
                    **workload.pod_shell(
                        "homelab-best-effort",
                        run_as_user=uid,
                        run_as_group=uid,
                        fs_group=uid,
                    ),
                    # DECIDED: no node affinity; the bound media-data local PV's
                    # nodeAffinity pins this pod to daniel-box, where the library lives, and
                    # a preference for any other node is dead.
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "navidrome-data",
                            "persistentVolumeClaim": {
                                "claimName": ctx["navidrome_k8s_claim"]
                            },
                        },
                        {
                            "name": "media",
                            "persistentVolumeClaim": {
                                "claimName": ctx["navidrome_k8s_media_claim"],
                                "readOnly": True,
                            },
                        },
                        {"name": "navidrome-tmp", "emptyDir": {"sizeLimit": "2Gi"}},
                        {"name": "navidrome-cache", "emptyDir": {"sizeLimit": "4Gi"}},
                    ],
                },
            },
        },
    }
