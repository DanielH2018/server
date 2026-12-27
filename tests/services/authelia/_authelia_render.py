"""The authelia role's rendered objects, and the `configuration.yml` inside its Secret."""

from _k8s_render import rendered_role_docs
from lib import yaml_fast
from lib.json_types import as_object


def authelia_doc(kind: str, name: str = "authelia") -> dict:
    """The one object of `kind` and `name` the role renders."""
    [doc] = [
        doc
        for _role, _file, doc in rendered_role_docs("authelia")
        if doc["kind"] == kind and doc["metadata"]["name"] == name
    ]
    return doc


def pod_spec(name: str = "authelia") -> dict:
    return authelia_doc("Deployment", name)["spec"]["template"]["spec"]


def raw_config() -> str:
    """The `configuration.yml` text Authelia reads, before its template filter runs."""
    return authelia_doc("Secret", "authelia-config")["stringData"]["configuration.yml"]


def config() -> dict:
    return as_object(yaml_fast.safe_load(raw_config()), "configuration.yml")
