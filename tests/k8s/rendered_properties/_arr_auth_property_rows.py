"""Rendered-manifest property rows over the *arr apps' login settings.

`test_rendered_properties.py` runs these rows beside its own; the rules for what makes a row are
in its docstring.
"""

from _k8s_render import pod_spec
from _property_table import Property

_ARR_APPS = ("sonarr", "radarr", "lidarr", "prowlarr")
_ARR_AUTH = {
    "AUTH__METHOD": "Forms",
    "AUTH__REQUIRED": "DisabledForLocalAddresses",
    "SERVER__TRUSTEDNETWORKS": "10.42.0.0/16",
}


def _arr_app_containers(role: str, tpl: str, doc: dict):
    if doc.get("kind") != "Deployment" or role not in _ARR_APPS:
        return
    for container in pod_spec(doc).get("containers", []):
        if container["name"] == role:
            yield role, container


def _arr_auth_offence(role: str, container: dict) -> str | None:
    env = {e["name"]: e.get("value") for e in container.get("env", [])}
    for setting, want in _ARR_AUTH.items():
        got = env.get(f"{role.upper()}__{setting}")
        if got != want:
            return f"{role.upper()}__{setting} is {got!r}, not {want!r}"
    return None


def _container(name: str, **env: str) -> dict:
    return {"name": name, "env": [{"name": k, "value": v} for k, v in env.items()]}


ARR_AUTH_PROPERTIES = (
    Property(
        name="arr-apps-pin-forms-login-for-non-local-addresses",
        reason=(
            "Each *arr app keeps its login method in config.xml on a claim. A reset or restored "
            "config would otherwise come back with its Authentication Required field at the "
            "upstream default, so the env pins what the operator set: Forms, and no login from "
            "local addresses (#11574). The app sees a client's address only through a trusted "
            "proxy, so the pod network, and no wider range, is trusted (#12797)."
        ),
        select=_arr_app_containers,
        offence=_arr_auth_offence,
        red=("sonarr", _container("sonarr", SONARR__AUTH__METHOD="Forms")),
        green=(
            "sonarr",
            _container(
                "sonarr",
                SONARR__AUTH__METHOD="Forms",
                SONARR__AUTH__REQUIRED="DisabledForLocalAddresses",
                SONARR__SERVER__TRUSTEDNETWORKS="10.42.0.0/16",
            ),
        ),
        more_red=(
            (
                "radarr",
                _container(
                    "radarr",
                    RADARR__AUTH__METHOD="Basic",
                    RADARR__AUTH__REQUIRED="DisabledForLocalAddresses",
                    RADARR__SERVER__TRUSTEDNETWORKS="10.42.0.0/16",
                ),
            ),
            (
                "prowlarr",
                _container(
                    "prowlarr",
                    PROWLARR__AUTH__METHOD="Forms",
                    PROWLARR__AUTH__REQUIRED="DisabledForLocalAddresses",
                ),
            ),
            (
                "lidarr",
                _container(
                    "lidarr",
                    LIDARR__AUTH__METHOD="Forms",
                    LIDARR__AUTH__REQUIRED="DisabledForLocalAddresses",
                    LIDARR__SERVER__TRUSTEDNETWORKS="10.0.0.0/8",
                ),
            ),
        ),
        must_find=frozenset(_ARR_APPS),
    ),
)
