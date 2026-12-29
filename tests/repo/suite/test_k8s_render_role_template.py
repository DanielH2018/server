"""`render_role_template` renders under the host's precedence, and an override reaches it.

Pins the two decisions in its docstring that seven guards now depend on. The subject is
`authelia_k8s_redis_sessions`, which defaults true: Authelia's rendered configuration carries
the redis session block only when the flag holds, so the resolved value is visible in the
output and not just in the context.

No host_vars file overrides a role default, so the precedence half is driven by laying a
role default against an override rather than against a host.
"""

from lib import yaml_fast
from lib.json_types import as_object

from _k8s_render import host_context, render_role_template

_FLAG = "authelia_k8s_redis_sessions"


def _redis_declared(overrides: dict | None = None) -> bool:
    text = render_role_template("authelia", "config-secret.yaml", overrides)
    # Off the parsed session block, not a substring: comments name redis either way.
    secret: dict = as_object(yaml_fast.safe_load(text), "config-secret.yaml")
    config: dict = as_object(
        yaml_fast.safe_load(secret["stringData"]["configuration.yml"]),
        "configuration.yml",
    )
    return "redis" in config["session"]


def test_the_role_default_reaches_the_render():
    """No host_vars file sets the flag, so what the render carries is the role's own default."""
    assert _FLAG not in host_context()
    assert _redis_declared()


def test_an_override_beats_the_role_default():
    """Both directions, so an override silently ignored fails rather than agreeing."""
    assert not _redis_declared({_FLAG: False})
    assert _redis_declared({_FLAG: True})
