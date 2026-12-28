"""Every icon file in the homepage role reaches the pod.

The builder ships the files its `ICONS` list names, so a file outside the list is dead weight.

Run: uv run pytest tests/services/homepage/test_homepage_icons.py
"""

from _helpers import REPO
from _k8s_render import rendered_role_docs


def test_the_icons_configmap_ships_every_file_the_role_holds():
    [configmap] = [
        doc
        for _role, template, doc in rendered_role_docs("homepage")
        if template == "icons-configmap.yaml"
    ]
    files = {path.name for path in (REPO / "k8s/roles/homepage/files").iterdir()}

    assert set(configmap["binaryData"]) == files
