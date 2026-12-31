"""qbittorrent's Mullvad account lives in Secret qbittorrent-mullvad-account, projected beside the key.

The account number is all digits and stands alone in its field, so a Flux placeholder would
type it as a number, and target slice R2's PR 7b moved it out of qbittorrent-mullvad into a
Secret of its own. The sidecar still reads FILE__MULLVAD_ACCOUNT from <mount>/account, so the
Deployment's mount must project both Secrets. A volume that projected only the old Secret would
deploy green and leave the mullvad mod with no account file.
"""

from lib import yaml_fast
from lib.json_types import as_object
from _k8s_render import rendered_role_docs
from renderer.renderer_lib.cluster import render_tag
from renderer.template_filters.secret_stubs import stub_vars

ROLE = "qbittorrent"
MOUNT = "/mullvad"


def _docs(kind: str) -> dict[str, dict]:
    return {
        doc["metadata"]["name"]: doc
        for _role, _tpl, doc in rendered_role_docs(ROLE)
        if doc.get("kind") == kind
    }


def test_the_deployment_projects_both_secrets_at_the_mount():
    pod = _docs("Deployment")[ROLE]["spec"]["template"]["spec"]
    (sidecar,) = [c for c in pod["initContainers"] if c["name"] == "wireguard"]
    env = {e["name"]: e.get("value") for e in sidecar["env"]}
    assert env["FILE__MULLVAD_ACCOUNT"] == f"{MOUNT}/account"
    (mount,) = [m for m in sidecar["volumeMounts"] if m["mountPath"] == MOUNT]
    (volume,) = [v for v in pod["volumes"] if v["name"] == mount["name"]]
    names = [s["secret"]["name"] for s in volume["projected"]["sources"]]
    assert sorted(names) == ["qbittorrent-mullvad", "qbittorrent-mullvad-account"]
    secrets = _docs("Secret")
    assert [set(secrets[n]["stringData"]) for n in sorted(names)] == [
        {"key"},
        {"account"},
    ]
    assert volume["projected"]["defaultMode"] == 0o400


def test_an_int_account_renders_as_a_string() -> None:
    """SOPS types an all-digit account as an int, which the tree-wide string stubs cannot show."""
    files = render_tag(ROLE, {**stub_vars(), "mullvad_account": 123456}).files
    secret: dict = as_object(
        yaml_fast.safe_load(files["mullvad-account-secret.yaml"]), "account secret"
    )
    assert secret["stringData"]["account"] == "123456"
