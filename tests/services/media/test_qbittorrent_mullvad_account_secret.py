"""qbittorrent's Mullvad account lives in Secret qbittorrent-mullvad-account, projected beside the key.

The account number is all digits and stands alone in its field, so a Flux placeholder would
type it as a number, and target slice R2's PR 7b moved it out of qbittorrent-mullvad into a
Secret of its own. The sidecar still reads FILE__MULLVAD_ACCOUNT from <mount>/account, so the
Deployment's mount must project both Secrets. A volume that projected only the old Secret would
deploy green and leave the mullvad mod with no account file.
"""

import shutil

from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import SECRETS
from _helpers import K8S_ROLES
from _k8s_render import rendered_docs
from renderer.renderer_lib.cluster import render_tag
from renderer.shadow_diff import stub_vars

ROLE = "qbittorrent"
MOUNT = "/mullvad"
QUOTED = 'f"{ctx[key]}"'


def _docs(kind: str) -> dict[str, dict]:
    return {
        doc["metadata"]["name"]: doc
        for role, _tpl, doc in rendered_docs()
        if role == ROLE and doc.get("kind") == kind
    }


def test_the_account_has_a_secret_of_its_own():
    secrets = _docs("Secret")
    assert set(secrets["qbittorrent-mullvad-account"]["stringData"]) == {"account"}
    assert set(secrets["qbittorrent-mullvad"]["stringData"]) == {"key"}


def test_the_deployment_projects_both_secrets_at_the_mount():
    pod = _docs("Deployment")[ROLE]["spec"]["template"]["spec"]
    (sidecar,) = [c for c in pod["initContainers"] if c["name"] == "wireguard"]
    env = {e["name"]: e.get("value") for e in sidecar["env"]}
    assert env["FILE__MULLVAD_ACCOUNT"] == f"{MOUNT}/account"
    (mount,) = [m for m in sidecar["volumeMounts"] if m["mountPath"] == MOUNT]
    (volume,) = [v for v in pod["volumes"] if v["name"] == mount["name"]]
    names = [s["secret"]["name"] for s in volume["projected"]["sources"]]
    assert sorted(names) == ["qbittorrent-mullvad", "qbittorrent-mullvad-account"]
    assert volume["projected"]["defaultMode"] == 0o400


def _account_as_sops_types_it(tmp_path, value: str = QUOTED):
    """`stringData.account` with mullvad_account an int, as SOPS types it.

    The tree-wide renders bind every secret to a string stub, so they cannot see this. The
    render reads a copy of the role whose builder writes each value as `value`.
    """
    roles = tmp_path / "k8s" / "roles"
    shutil.copytree(K8S_ROLES / ROLE, roles / ROLE)
    (tmp_path / "secrets").symlink_to(SECRETS)
    source = roles / ROLE / "builder.py"
    source.write_text(source.read_text().replace(QUOTED, value))
    stubs = {**stub_vars(), "mullvad_account": 123456}
    text = render_tag(ROLE, stubs, roles=roles).files["mullvad-account-secret.yaml"]
    secret: dict = as_object(yaml_fast.safe_load(text), "mullvad-account-secret.yaml")
    return secret["stringData"]["account"]


def test_an_int_account_renders_as_a_string(tmp_path):
    assert _account_as_sops_types_it(tmp_path) == "123456"


def test_an_unquoted_account_renders_as_an_int(tmp_path):
    # Without the quoted form the replace is a no-op and the test renders the builder
    # unchanged.
    assert QUOTED in (K8S_ROLES / ROLE / "builder.py").read_text()
    assert _account_as_sops_types_it(tmp_path, "ctx[key]") == 123456
