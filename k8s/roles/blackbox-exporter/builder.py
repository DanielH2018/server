"""blackbox-exporter's manifests: its modules, its Deployment and its scrape Service."""

from renderer.builders import edge, workload
from renderer.builders.payload import role_file
from renderer.builders.role import Context, Manifest
from renderer.template_filters.entry_fields import lan_hostnames

NAME = "blackbox-exporter"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "configmap.yaml": [configmap(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "service.yaml": [edge.default_service(ctx)],
    }


def configmap(ctx: Context) -> Manifest:
    """The exporter's modules, from `files/blackbox.yml` with its domain filled in.

    The modules sit inside the manifests the shared rollout gate hashes, so an edit to a
    module rolls the pod without a `checksum/` pod annotation of its own.
    """
    modules = role_file(ctx, "files/blackbox.yml").replace("__DOMAIN__", ctx["domain"])
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": NAME, "namespace": ctx["k8s_namespace"]},
        "data": {"blackbox.yml": modules + "\n"},
    }


def ingress_host_aliases(ctx: Context) -> list[Manifest]:
    """The `hostAliases` that pin every cluster-served LAN name to the ingress VIP.

    The probes dial every ingress name, so each one resolves to the ingress VIP, never
    through CoreDNS, whose upstreams can answer the public wildcard `*.local.<domain>` with
    the wrong address. The pin keeps a CoreDNS or Pi-hole fault out of the probe path.
    """
    domain = ctx["domain"]
    return [
        {
            "ip": ctx["k3s_metallb_ingress_vip"],
            "hostnames": [
                # Fronts no workload, so no Host() router outranks the edge self-check
                # (priority is rule length).
                # test_the_all_clear_probe_host_fronts_no_route keeps it unrouted.
                f"edge-selfcheck.local.{domain}",
                *(f"{name}.local.{domain}" for name in lan_hostnames(ctx["services"])),
            ],
        }
    ]


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    uid = ctx["blackbox_exporter_k8s_uid"]
    # /-/healthy proves the process answers, not that a module still probes correctly.
    health = {"path": "/-/healthy", "port": port}
    container = {
        "name": NAME,
        "image": ctx["blackbox_exporter_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        # Named explicitly: the mount below shadows the image's own /etc/blackbox_exporter.
        "args": [
            "--config.file=/etc/blackbox_exporter/blackbox.yml",
            # At info every SSO probe logs two redirect lines; the verdict is probe_success.
            # --log.level does not reach a probe's own lines. A failed probe logs at error.
            "--log.prober=warn",
        ],
        "ports": [{"containerPort": port}],
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": [
            {
                "name": "blackbox-exporter-config",
                "mountPath": "/etc/blackbox_exporter",
                "readOnly": True,
            }
        ],
        "readinessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 15,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["blackbox_exporter_k8s_cpu_limit"],
            mem_limit=ctx["blackbox_exporter_k8s_mem_limit"],
            cpu_request=ctx["blackbox_exporter_k8s_cpu_request"],
            mem_request=ctx["blackbox_exporter_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": NAME, "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": NAME}},
            "template": {
                "metadata": {"labels": {"app": NAME, "netpol-baseline": "enforced"}},
                "spec": {
                    **workload.pod_shell(
                        "homelab-standard",
                        run_as_user=uid,
                        run_as_group=uid,
                        fs_group=uid,
                    ),
                    "hostAliases": ingress_host_aliases(ctx),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "blackbox-exporter-config",
                            "configMap": {"name": NAME},
                        }
                    ],
                },
            },
        },
    }
