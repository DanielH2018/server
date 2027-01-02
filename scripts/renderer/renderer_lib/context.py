"""The variable context a template renders with, in Ansible's precedence.

The renderer and every test that renders build their context here, so none layers the shared
vars files, a host's own file and role defaults itself: a check that renders with the wrong
precedence checks a value no deploy produces (failure class 2 in
``docs/claude/review/failure-classes.md``).

The layers, weakest first::

    role defaults < the shared vars files < a host's own file < services, hosts < overrides

Role defaults are Ansible's weakest layer, so an inventory key of the same name wins.
``homelab-render host`` renders a component of a host package, which has no role, and passes
its ``component.yml`` ``defaults:`` map as ``component_defaults``, at the role defaults' place.
``services`` is ``k8s/services.yml``'s entries, every k8s service, whichever host renders.
``hosts`` maps each host to its literal host_vars values (`_hosts`). ``overrides`` is what a
caller supplies that no file holds: each secret's stub or sentinel, as Ansible's ``-e @FILE``
lays extra vars, or the role's ``container_item``.

A name no layer holds stays undefined, and so does a variable whose value reads one, so a
template that reads either stops the render.

Typical usage example:

    ctx = render_context(K8S_ROLES / "littlelink", overrides=stub_vars())
"""

from pathlib import Path

from lib.estate import (
    REPO_INVENTORY,
    Inventory,
    inventory_layers,
    role_defaults,
)
from lib.inventory_lists import host_names
from lib.render_guard import host_layer, k8s_services
from lib.repo_paths import K8S_ROLES
from renderer.renderer_lib.resolve_vars import failed_key, resolve_vars


def render_context(
    path: Path | None,
    host: str | None = None,
    overrides: dict | None = None,
    *,
    inventory: Inventory = REPO_INVENTORY,
    component_defaults: dict | None = None,
) -> dict:
    """The resolved context a template under `path` renders with, `overrides` on top.

    The arguments are `context_and_dropped`'s. Returns a fresh dict, safe for the caller to
    extend.
    """
    return context_and_dropped(
        path,
        host,
        overrides,
        inventory=inventory,
        component_defaults=component_defaults,
    )[0]


def context_and_dropped(
    path: Path | None,
    host: str | None = None,
    overrides: dict | None = None,
    *,
    inventory: Inventory = REPO_INVENTORY,
    component_defaults: dict | None = None,
    withhold: frozenset[str] = frozenset(),
) -> tuple[dict, dict[str, str]]:
    """`render_context`'s dict, and why each variable left out of it would not expand.

    Args:
        path: A role template, laid out ``roles/<plane>/<role>/templates/<name>``, or the
            role directory itself. The role's ``defaults/main.yml`` is the weakest layer. None
            for a render with no role, which then has no role defaults layer.
        host: The inventory host whose own file goes over the shared ones. None renders with no
            host layer. A k8s role takes none, and reads a host's value through ``hosts``.
        overrides: Values laid over every file layer. They go in before anything resolves as
            well as on top after, so a default aliasing an overridden name (``x: "{{ secret
            }}"``) expands to the override.
        inventory: Where the vars files live; the repo's own unless a test says not.
        component_defaults: A host component's ``defaults:`` map, layered with the role
            defaults. A host's value of the same name therefore wins, which an ``overrides``
            entry would not.
        withhold: Names removed from every layer before anything resolves. Host mode passes
            every secret's name, and a value that reads one is dropped too.
    """
    role_dir = None
    if path is not None:
        role_dir = path.parents[1] if path.parent.name == "templates" else path
    overrides = overrides or {}
    raw = {
        **inventory_layers(
            {
                **(role_defaults(role_dir) if role_dir else {}),
                **(component_defaults or {}),
            },
            inventory.shared_layer(cluster=_is_cluster(role_dir, host)),
            _host_layer(inventory, host),
        ),
        **({"role_path": str(role_dir)} if role_dir else {}),
        "services": k8s_services(inventory.services),
        "hosts": _hosts(inventory),
        **overrides,
    }
    resolved, dropped = _resolve(
        {key: value for key, value in raw.items() if key not in withhold}
    )
    return {**resolved, **overrides}, dropped


def _is_cluster(role_dir: Path | None, host: str | None) -> bool:
    return host is None and role_dir is not None and K8S_ROLES in role_dir.parents


def _host_layer(inventory: Inventory, host: str | None) -> dict:
    return host_layer(inventory.host_vars, host) if host else {}


# The host_vars `hosts` carries for each host, each only while its value holds no Jinja.
_HOSTS_KEYS = (
    "server_ip",
    "claude_agent_ssh_login_enabled",
    "ssh_host_ed25519_key",
    "ssh_machine_key",
    "render_gid",
    "claude_code_triage_enabled",
    "k3s_node_static_link",
    "k3s_node_wifi_standby_address",
)


def _hosts(inventory: Inventory) -> dict[str, dict]:
    """Each host's literal values of ``_HOSTS_KEYS``, keyed by host name.

    ``group_vars``' ``k8s_pi_client_ip`` reads the Pi's address this way, so a strict render
    needs it. A value goes in only while it holds no Jinja: here it would resolve against the rendered host's context, so a Pi value
    such as ``"{{ server_ip }}"`` would come out as daniel-box's address. A caller needing more
    passes its own ``hosts``.
    """
    found = {}
    for host in host_names(inventory.host_vars):
        layer = host_layer(inventory.host_vars, host)
        literal = {
            key: layer[key]
            for key in _HOSTS_KEYS
            if key in layer and not _holds_jinja(layer[key])
        }
        if literal:
            found[host] = literal
    return found


def _holds_jinja(value: object) -> bool:
    if isinstance(value, str):
        return "{{" in value or "{%" in value
    if isinstance(value, dict):
        return any(_holds_jinja(k) or _holds_jinja(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_holds_jinja(v) for v in value)
    return False


def _resolve(raw: dict) -> tuple[dict, dict[str, str]]:
    """`raw` expanded against itself, and each key dropped because its expansion raised.

    When a key raises, it is dropped from both the values and their context, and the rest
    resolve whole again, so a value reading a dropped key raises and is dropped too.
    """
    remaining = dict(raw)
    dropped: dict[str, str] = {}
    while True:
        try:
            return resolve_vars(remaining, remaining), dropped
        except Exception as exc:
            key = failed_key(exc)
            if key is None or key not in remaining:
                raise
            dropped[key] = str(exc)
            del remaining[key]
