"""tft-assistant's manifests: the page server and the crawler in one pod, and their edge."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest

SECRET = "tft-assistant-secrets"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        # DECIDED: the route goes to the Service's cluster IP, not to the pod. The crawler
        # container can restart while the page is up. Traefik then skips the unready pod, and
        # kube-proxy keeps routing to it through the Service's `publishNotReadyAddresses`.
        "ingressroute.yaml": edge.default_ingressroutes(
            ctx, rate_limit="rate-limit-tft-assistant", native_lb=True
        ),
        "networkpolicy.yaml": [edge.egress(ctx, "tft-assistant")],
        "secret.yaml": [secret(ctx)],
        "service.yaml": [service(ctx)],
    }


def secret(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": SECRET, "namespace": ctx["k8s_namespace"]},
        "type": "Opaque",
        "stringData": {"RIOT_API_KEY": ctx["riot_api_key"]},
    }


def service(ctx: Context) -> Manifest:
    """The Service of the entry, which keeps its endpoint while the pod is unready."""
    default = edge.default_service(ctx)
    # The field keeps the endpoint `ready` for kube-proxy and does nothing for Traefik on its own,
    # so the role's IngressRoute sets `nativeLB`.
    # DECIDED: the page keeps its endpoint while the pod is unready. A crawler that restarts makes
    # the whole pod unready, and the web container beside it still serves the last page. The cost:
    # a web container with no page yet answers 404 instead of 503.
    return {**default, "spec": {"publishNotReadyAddresses": True, **default["spec"]}}


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    image = ctx["tft_assistant_k8s_image"]
    uid = ctx["tft_assistant_k8s_uid"]
    # The image's own command is the crawler. This container serves the page the crawler
    # builds, from the same volume, and the edits a reader makes on it. It holds no key.
    # Its state directory is /state, so its edit store is /state/keep/edits.db, on the kept
    # claim. The kept claim cannot mount under /data here: /data is read-only in this
    # container, and the runtime cannot create a mount point inside a read-only mount.
    web = {
        "name": "tft-assistant",
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "args": ["serve", "--site", "/data/site", "--port", str(port)],
        "env": [{"name": "TFT_STATE_DIR", "value": "/state"}],
        "ports": [{"containerPort": port}],
        "securityContext": workload.hardened_security_context(non_root=True),
        # Not the page: it is megabytes, and the kubelet hangs up after 10 KB of an answer,
        # which the server logs as an error each time. /api/health is a few bytes and 503
        # until a page exists.
        "readinessProbe": {
            "httpGet": {"path": "/api/health", "port": port},
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "tcpSocket": {"port": port},
            "initialDelaySeconds": 15,
            "periodSeconds": 30,
        },
        "volumeMounts": [
            {"name": "tft-assistant-data", "mountPath": "/data", "readOnly": True},
            {"name": "tft-assistant-keep", "mountPath": "/state/keep"},
        ],
        "resources": workload.container_resources(
            cpu_limit=ctx["tft_assistant_k8s_cpu_limit"],
            mem_limit=ctx["tft_assistant_k8s_mem_limit"],
            cpu_request=ctx["tft_assistant_k8s_cpu_request"],
            mem_request=ctx["tft_assistant_k8s_mem_request"],
        ),
    }
    crawler = {
        "name": "tft-assistant-crawler",
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "args": ["refresh", "--out", "/data/site"],
        "env": [
            {
                "name": "RIOT_API_KEY",
                "valueFrom": {"secretKeyRef": {"name": SECRET, "key": "RIOT_API_KEY"}},
            }
        ],
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": [
            {"name": "tft-assistant-data", "mountPath": "/data"},
            {"name": "tft-assistant-keep", "mountPath": "/data/keep"},
            {"name": "tft-assistant-tmp", "mountPath": "/tmp"},
        ],
        "resources": workload.container_resources(
            cpu_limit=ctx["tft_assistant_k8s_crawler_cpu_limit"],
            mem_limit=ctx["tft_assistant_k8s_crawler_mem_limit"],
            cpu_request=ctx["tft_assistant_k8s_crawler_cpu_request"],
            mem_request=ctx["tft_assistant_k8s_crawler_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "tft-assistant", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # The match store is SQLite on an RWO claim, and two crawlers would share
            # one API key's rate limit.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "tft-assistant"}},
            "template": {
                "metadata": {
                    "labels": {"app": "tft-assistant", "netpol-baseline": "enforced"}
                },
                "spec": {
                    **workload.pod_shell(
                        "homelab-best-effort",
                        run_as_user=uid,
                        run_as_group=uid,
                        fs_group=uid,
                    ),
                    # DECIDED: pinned to the node with memory to spare. A page build holds a
                    # selection's boards in memory, over 1 GB once an hour, and the scheduler
                    # places by requests, not by use.
                    "nodeSelector": {
                        "kubernetes.io/hostname": ctx["tft_assistant_k8s_node"]
                    },
                    # Both processes are PID 1 with no SIGTERM handler, so the kernel drops the
                    # signal and a longer grace only delays the kill. A host shutdown cuts off
                    # the volumes of a pod that is still running at 30 seconds.
                    "terminationGracePeriodSeconds": 5,
                    "containers": [web, crawler],
                    "volumes": [
                        {
                            "name": "tft-assistant-data",
                            "persistentVolumeClaim": {
                                "claimName": ctx["tft_assistant_k8s_claim"]
                            },
                        },
                        {
                            "name": "tft-assistant-keep",
                            "persistentVolumeClaim": {
                                "claimName": ctx["tft_assistant_k8s_keep_claim"]
                            },
                        },
                        {"name": "tft-assistant-tmp", "emptyDir": {}},
                    ],
                },
            },
        },
    }
