"""crowdsec's manifests: the LAPI pod, the node agents, the jobs sidecar's code and the home-IP lookup."""

from renderer.builders.role import Context, Manifest

from .builder_lib.config import config_secret, env_secret
from .builder_lib.engine import deployment, service
from .builder_lib.jobs import (
    home_ips_configmap,
    home_ips_cronjob,
    home_ips_rbac,
    jobs_configmap,
    jobs_rbac,
)
from .builder_lib.node_agent import node_agent_acquis, node_agent_daemonset


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "config-secret.yaml": [config_secret(ctx), env_secret(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "home-ips-configmap.yaml": [home_ips_configmap(ctx)],
        "home-ips-cronjob.yaml": [home_ips_cronjob(ctx)],
        "home-ips-rbac.yaml": home_ips_rbac(ctx),
        "jobs-configmap.yaml": jobs_configmap(ctx),
        "jobs-rbac.yaml": jobs_rbac(ctx),
        "node-agent-acquis.yaml": [node_agent_acquis(ctx)],
        "node-agent-daemonset.yaml": [node_agent_daemonset(ctx)],
        "service.yaml": [service(ctx)],
    }
