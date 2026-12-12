"""pihole's manifests: two Pi-hole instances with an unbound sidecar, their config and their Services."""

from renderer.builders import edge, workload
from renderer.builders.payload import opaque_secret, public_payload, role_file
from renderer.builders.role import Context, Manifest
from renderer.template_filters.service_tier import tier_priority_class

NAME = "pihole"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "configmap.yaml": [configmap(ctx)],
        "deployment.yaml": [deployment(ctx, NAME, ctx["pihole_k8s_claim"])],
        # A second file, and its own Kustomization, so an image-pin bump does not change both
        # pod templates in one apply: the controller would Recreate-cycle both instances in the
        # same second. `pihole-deferred` applies this one after instance 1 is serving again.
        "deployment-2.yaml": [deployment(ctx, "pihole-2", ctx["pihole_k8s_claim_2"])],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "secret.yaml": [
            opaque_secret(
                ctx,
                "pihole-env",
                {"FTLCONF_webserver_api_password": f"{ctx['pihole_password']}"},
            )
        ],
        "service.yaml": services(ctx),
    }


def configmap(ctx: Context) -> Manifest:
    """The dnsmasq and unbound config, and the root hints and anchor unbound-seed copies.

    The LAN wildcard answers the cluster ingress VIP, because k8s services route natively.
    The shared dnsmasq template defaults its wildcard to the rendering host's `server_ip`,
    which would be daniel-box here.
    """
    config = {
        **ctx,
        "pihole_wildcard_ip": ctx["k3s_metallb_ingress_vip"],
        "pihole_unbound_port": ctx["pihole_k8s_unbound_port"],
    }
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "pihole-dns-config", "namespace": ctx["k8s_namespace"]},
        "data": {
            "02-wildcard.conf": public_payload(config, "config/pihole-dnsmasq.conf.j2"),
            "my_settings.conf": public_payload(config, "config/pihole-unbound.conf.j2"),
            # internic's named.root and the DS records of IANA's root-anchors.xml: refresh
            # them when either source changes.
            "unbound-root-hints": role_file(ctx, "files/unbound/named.root") + "\n",
            "unbound-trust-anchor": role_file(ctx, "files/unbound/root-trust-anchor.ds")
            + "\n",
        },
    }


def services(ctx: Context) -> list[Manifest]:
    port = ctx["container_item"]["port"]
    namespace = ctx["k8s_namespace"]
    return [
        # Instance 1 only: admin sessions live in one FTL's memory, so round-robin 401s.
        # DNS stays balanced across both because queries are stateless; do not "fix" this
        # split.
        _web_service(namespace, NAME, "pihole", port),
        # Instance 2's web port, for pihole-exporter only: scraping one instance reports
        # half the queries. No IngressRoute: a second admin route would reintroduce the
        # random 401s.
        _web_service(namespace, "pihole-2-web", "pihole-2", port),
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {
                "name": "pihole-dns",
                "namespace": namespace,
                # The LAN DNS seam: one pinned VIP the router's DHCP DNS option points at.
                "annotations": {"metallb.io/loadBalancerIPs": ctx["pihole_k8s_lan_ip"]},
            },
            "spec": {
                "type": "LoadBalancer",
                # Pinned because CoreDNS forwards here by address; see coredns_upstreams.
                "clusterIP": ctx["pihole_k8s_dns_cluster_ip"],
                # Preserves real client addresses in Pi-hole's per-client query log. Safe on
                # a single node.
                "externalTrafficPolicy": "Local",
                "selector": {"app": NAME},
                "ports": [
                    {
                        "name": "dns-udp",
                        "port": 53,
                        "targetPort": 53,
                        "protocol": "UDP",
                    },
                    {
                        "name": "dns-tcp",
                        "port": 53,
                        "targetPort": 53,
                        "protocol": "TCP",
                    },
                ],
            },
        },
    ]


def _web_service(namespace: str, name: str, instance: str, port: int) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": name, "namespace": namespace},
        "spec": {
            "selector": {"app": NAME, "instance": instance},
            "ports": [{"name": "web", "port": port, "targetPort": port}],
        },
    }


def unbound_seed(ctx: Context) -> Manifest:
    """The init container that seeds unbound's run directory.

    unbound rewrites its trust anchor beside the root hints there, and its scratch image has
    no cp to seed that emptyDir itself.
    """
    return {
        "name": "unbound-seed",
        "image": ctx["pihole_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["cp", "/seed/root.hints", "/seed/root.key", "/var/unbound/"],
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=1000, run_as_group=1000
        ),
        "volumeMounts": [
            {"name": "unbound-seed", "mountPath": "/seed", "readOnly": True},
            {"name": "unbound-run", "mountPath": "/var/unbound"},
        ],
        "resources": workload.container_resources(
            cpu_limit="100m", mem_limit="32Mi", cpu_request="10m", mem_request="8Mi"
        ),
    }


def pihole(ctx: Context) -> Manifest:
    """The Pi-hole container.

    No `depends_on`: FTL retries its upstream and readiness keeps the Services dark until
    DNS works.
    """
    return {
        "name": NAME,
        "image": ctx["pihole_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [
            {"containerPort": 53, "protocol": "UDP"},
            {"containerPort": 53, "protocol": "TCP"},
            {"containerPort": ctx["container_item"]["port"], "protocol": "TCP"},
        ],
        "env": [
            {"name": "TZ", "value": ctx["tz"]},
            {
                "name": "FTLCONF_dns_upstreams",
                "value": f"127.0.0.1#{ctx['pihole_k8s_unbound_port']}",
            },
            {"name": "FTLCONF_dns_listeningMode", "value": "all"},
            {"name": "FTLCONF_misc_etc_dnsmasq_d", "value": "true"},
        ],
        # envFrom keeps the password out of the pod spec, which the read-only kubeconfig can
        # read.
        "envFrom": [{"secretRef": {"name": "pihole-env"}}],
        # Root by image design: start.sh sets file caps (SETFCAP) and chowns /etc/pihole
        # before dropping. No NET_RAW: that was for DHCP raw sockets and this pod is
        # DNS-only.
        "securityContext": workload.hardened_security_context(
            writable_root="start.sh exits when setcap cannot write /usr/bin/pihole-FTL",
            add=[
                "CHOWN",
                "DAC_OVERRIDE",
                "NET_ADMIN",
                "NET_BIND_SERVICE",
                "SETFCAP",
                "SETUID",
                "SETGID",
                "SYS_NICE",
            ],
        ),
        "volumeMounts": [
            {"name": "etc-pihole", "mountPath": "/etc/pihole"},
            # Only this one key: the ConfigMap also holds unbound's config, and dnsmasq parses
            # EVERY file in its conf-dir. Mounting my_settings.conf here would kill FTL at
            # startup.
            {
                "name": "dns-config",
                "mountPath": "/etc/dnsmasq.d/02-wildcard.conf",
                "subPath": "02-wildcard.conf",
                "readOnly": True,
            },
        ],
        # pi.hole is answered by FTL itself, so readiness does not depend on internet
        # reachability.
        "readinessProbe": {
            "exec": {
                "command": [
                    "dig",
                    "+short",
                    "+tries=1",
                    "+time=2",
                    "@127.0.0.1",
                    "pi.hole",
                ]
            },
            "periodSeconds": 10,
        },
        "livenessProbe": {"tcpSocket": {"port": 53}, "periodSeconds": 30},
        # First boot builds gravity from scratch (~200k domains), so allow a generous window.
        "startupProbe": {
            "tcpSocket": {"port": 53},
            "periodSeconds": 10,
            "failureThreshold": 60,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["pihole_k8s_cpu_limit"],
            mem_limit=ctx["pihole_k8s_mem_limit"],
            cpu_request=ctx["pihole_k8s_cpu_request"],
            mem_request=ctx["pihole_k8s_mem_request"],
        ),
    }


def unbound(ctx: Context) -> Manifest:
    """The unbound sidecar.

    It starts as root to read its config, then drops to unbound: SETUID and SETGID only, and
    its port is above 1024. `drill-hc` passes its arguments to drill, and DNSSEC validation
    can be slow, so the probes wait 30s.
    """
    probe = {
        "command": [
            "drill-hc",
            "-p",
            str(ctx["pihole_k8s_unbound_port"]),
            "@127.0.0.1",
            "dnssec.works",
        ]
    }
    return {
        "name": "unbound",
        "image": ctx["pihole_k8s_unbound_image"],
        "imagePullPolicy": "IfNotPresent",
        "securityContext": workload.hardened_security_context(add=["SETUID", "SETGID"]),
        "volumeMounts": [
            {"name": "unbound-run", "mountPath": "/var/unbound"},
            {
                "name": "dns-config",
                "mountPath": "/etc/unbound/custom.conf.d/my_settings.conf",
                "subPath": "my_settings.conf",
                "readOnly": True,
            },
        ],
        "readinessProbe": {"exec": probe, "periodSeconds": 30, "timeoutSeconds": 30},
        "livenessProbe": {
            "exec": probe,
            "periodSeconds": 60,
            "timeoutSeconds": 30,
            "failureThreshold": 3,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["pihole_k8s_unbound_cpu_limit"],
            mem_limit=ctx["pihole_k8s_unbound_mem_limit"],
            cpu_request=ctx["pihole_k8s_unbound_cpu_request"],
            mem_request=ctx["pihole_k8s_unbound_mem_request"],
        ),
    }


def deployment(ctx: Context, name: str, claim: str) -> Manifest:
    """The Deployment of the Pi-hole instance `name`, which keeps its state on `claim`.

    One body renders both instances, so the second cannot drift from the first.
    """
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "spec": {
            # ReadWriteOnce PVC on single-replica Longhorn: a rolling update would deadlock
            # on the volume.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": NAME}},
            "template": {
                "metadata": {
                    "labels": {
                        "app": NAME,
                        "netpol-baseline": "enforced",
                        # Pod-only: not in the immutable selector. `kubectl exec
                        # deploy/<name>` picks any pod.
                        "instance": name,
                    }
                },
                "spec": {
                    # Pinned to the VIP-announcing node while the MetalLB L2Advertisement is
                    # pinned to daniel-box: with externalTrafficPolicy Local, a VIP-backed
                    # pod on the other node makes the announcer DROP all forwarded LAN
                    # traffic (the post-boot DNS blackout).
                    # DECIDED: permanent posture (operator 2026-08-14) — with ETP Local
                    # load-bearing for client IPs, announcement and placement stay on one
                    # node as a unit; this pin only ever moves together with the
                    # L2Advertisement nodeSelector.
                    # BOTH instances pin here, deliberately. Every VIP is announced from a
                    # single node (k8s/roles/metallb/builder.py, marked PERMANENT), and
                    # externalTrafficPolicy: Local means a pod on the other node would
                    # receive nothing. Redundancy here is against a rollout, not against
                    # node loss.
                    "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
                    # Edge/auth/DNS eviction ordering; see k8s/roles/cluster-base/builder.py.
                    **workload.pod_shell(tier_priority_class(ctx["services"], NAME)),
                    "initContainers": [unbound_seed(ctx)],
                    "containers": [pihole(ctx), unbound(ctx)],
                    "volumes": [
                        {
                            "name": "etc-pihole",
                            "persistentVolumeClaim": {"claimName": claim},
                        },
                        {
                            "name": "dns-config",
                            "configMap": {"name": "pihole-dns-config"},
                        },
                        {
                            "name": "unbound-seed",
                            "configMap": {
                                "name": "pihole-dns-config",
                                "items": [
                                    {"key": "unbound-root-hints", "path": "root.hints"},
                                    {"key": "unbound-trust-anchor", "path": "root.key"},
                                ],
                            },
                        },
                        {"name": "unbound-run", "emptyDir": {}},
                    ],
                },
            },
        },
    }
