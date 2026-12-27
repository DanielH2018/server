"""slskd joins Soulseek's distributed network only when it shares something.

The network delivers strangers' searches and has each client relay them, so a client with no
shared directory spends bandwidth on searches it can never answer.
"""

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object


def test_slskd_is_off_the_distributed_network_exactly_while_it_shares_nothing():
    docs: list[dict] = [
        as_object(d, "slskd deployment.yaml")
        for d in yaml_fast.safe_load_all(
            render_role_template("slskd", "deployment.yaml")
        )
        if d
    ]
    [deployment] = docs
    [slskd] = [
        c
        for c in deployment["spec"]["template"]["spec"]["containers"]
        if c["name"] == "slskd"
    ]
    env = {e["name"]: e.get("value") for e in slskd["env"]}

    disabled = env.get("SLSKD_SLSK_NO_DNET") == "true"
    assert disabled == ("SLSKD_SHARED_DIR" not in env)
