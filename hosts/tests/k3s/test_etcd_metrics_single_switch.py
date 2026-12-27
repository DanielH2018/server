"""Pins the etcd-metrics port and its only consumer to ONE variable.

Two roles have to agree for etcd metrics to be readable, and they are applied by different
paths: daniel-box's host package sets `etcd-expose-metrics` in `k3s_server_config`
(hosts/components/k3s-server, since H6.4b), and `observability` gates its `etcd` scrape
job (deploy.yml). Either half
alone is a silent fault rather than a loud one:

  * flag without job  — the port binds 0.0.0.0 for nobody. A control-plane port is open, and
    the reason it was opened is nowhere in the running config.
  * job without flag  — Prometheus scrapes a loopback-bound port from the pod network, the
    target reads down forever, and Scrape Targets pages for a service that was never armed.

Neither shows up in a single render, because both halves render perfectly well on their own.
So the guard is that both halves move with `k3s_etcd_expose_metrics`, defined once in
k8s/vars.yml, exactly as `k3s_audit_log_path` is shared by setup/k3s and loki-homelab's
Alloy shipper for the same two-roles-one-fact reason.

The scrape half is read from TWO renders of `prometheus.yml.j2`, one with the switch armed and
one with it off, rather than from the template's text. Reading the text meant walking back to
the nearest `{% if %}` line and matching the variable's name in it — which holds only while the
gate is spelled that way, and a condition spelled any other way left the guard matching nothing
(#3202). The two renders say the same thing about the live template and also fail on a gate
keyed to a different variable.

This deliberately does not assert the variable's VALUE. Off is the shipped default and armed
is a legitimate operator choice; what must not happen is the two halves diverging.
"""

from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K3S_SERVER
from _k8s_render import render_role_template


_SWITCH = "k3s_etcd_expose_metrics"
_JOB = "- job_name: etcd"
_COMPONENT = K3S_SERVER / "component.yml"


def _prometheus_config(switch: bool) -> str:
    """The rendered Prometheus config with the etcd switch set to `switch`."""
    text = render_role_template("observability", "prometheus.yaml", {_SWITCH: switch})
    configmap: dict = as_object(
        next(iter(yaml_fast.safe_load_all(text))), "prometheus-config"
    )
    return configmap["data"]["prometheus.yml"]


def test_the_k3s_flag_is_gated_on_the_switch():
    """`etcd-expose-metrics` takes its value from the switch and nothing else."""
    component: dict = as_object(
        yaml_fast.safe_load(_COMPONENT.read_text()), "k3s-server component.yml"
    )
    defaults = component["defaults"]
    flag = defaults["k3s_server_config"].get("etcd-expose-metrics")
    assert flag == f"{{{{ {_SWITCH} }}}}", (
        f"k3s_server_config's etcd-expose-metrics must be `{{{{ {_SWITCH} }}}}`, got {flag!r}"
    )


def test_the_scrape_job_is_gated_on_the_same_switch():
    """The `etcd` job appears when the switch is armed and not when it is off.

    Both directions, because each alone passes on a defect: present-when-armed passes on an
    unconditional job, and absent-when-off passes on a job that never renders at all.
    """
    armed = _prometheus_config(True)
    assert _JOB in armed, (
        f"observability declares no `etcd` scrape job even with {_SWITCH} armed, so arming "
        "the switch opens a control-plane port for nobody"
    )
    off = _prometheus_config(False)
    assert _JOB not in off, (
        f"the `etcd` job renders with {_SWITCH} off, so Prometheus scrapes a loopback-bound "
        "port from the pod network and Scrape Targets pages for a service never armed"
    )
