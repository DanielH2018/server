"""A rotation of a key another role's Secret holds rolls the flux-owned reader (#5416).

pihole-exporter reads `PIHOLE_PASSWORD` from the pihole role's `pihole-env` Secret. The
render below is real, through `homelab_render.cluster`, with a copy of the tree's encrypted
secrets that differs in one ciphertext.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_cross_role_restart.py
"""

from _helpers import copy_digest_inputs, rotate_secret

from lib.exit_codes import RENDER_OK
from renderer.renderer_lib.documents import parse_documents
from renderer import homelab_render
from renderer.renderer_lib.pod_names import any_pod_template
from renderer.renderer_lib.restart import RESTART_ANNOTATION

TAG = "pihole-exporter"


def _exporter_checksum(tree, name: str) -> str | None:
    """The exporter Deployment's `checksum/restart`, rendered from `tree`'s secrets."""
    out = tree / name
    code = homelab_render.cluster(out, [TAG], None, secrets_dir=tree / "secrets")
    assert code == RENDER_OK
    found = {}
    paths = sorted((out / "cluster" / TAG).glob("*.yaml"))
    assert len(paths) >= 2
    for path in paths:
        for obj, _ in parse_documents([path.read_text()]):
            template = any_pod_template(obj)
            if template is not None:
                annotations = (template.get("metadata") or {}).get("annotations") or {}
                found[obj.name] = annotations.get(RESTART_ANNOTATION)
    return found[TAG]


def test_a_pihole_password_rotation_moves_the_pihole_exporter_checksum(tmp_path):
    copy_digest_inputs(tmp_path)
    before = _exporter_checksum(tmp_path, "before")
    rotate_secret(tmp_path, "pihole_password")
    after = _exporter_checksum(tmp_path, "after")
    assert before is not None, f"{TAG} carries no {RESTART_ANNOTATION}"
    assert before != after
