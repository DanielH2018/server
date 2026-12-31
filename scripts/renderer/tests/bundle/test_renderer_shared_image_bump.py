"""A bump of an image pinned in `k8s/vars.yml` moves each tag that runs it, and no other tag.

`promote` waits on the changed set read from the two bundles' `digests.json`, and `land.sh`
gates it, so this is how a one-line bump of a shared pin reaches its roles.

Run: uv run pytest scripts/renderer/tests/bundle/test_renderer_shared_image_bump.py
"""

import yaml

from deploy_tools.changed_set import changed_set
from lib.estate import REPO_INVENTORY, Inventory, shared_vars
from renderer.renderer_lib.bundle import CLUSTER_DIR, digests
from renderer.renderer_lib.cluster import render_tag
from renderer.template_filters.secret_stubs import stub_vars

# game-stats runs k8s_python_image in its pod, headlamp in its verify Job alone, karma nowhere.
RUN_IT = {"game-stats", "headlamp"}
TAGS = (*sorted(RUN_IT), "karma")


def _digests(inventory: Inventory) -> dict:
    stubs = stub_vars()
    return digests(
        {
            f"{CLUSTER_DIR}/{directory}/{name}": text.encode()
            for tag in TAGS
            for directory, files in render_tag(tag, stubs, inventory=inventory)
            .directories()
            .items()
            for name, text in files.items()
        },
        TAGS,
    )


def test_a_bump_of_a_shared_pin_moves_the_tags_that_run_it_and_no_other(tmp_path):
    bumped = tmp_path / "vars.yml"
    bumped.write_text(
        yaml.safe_dump(shared_vars() | {"k8s_python_image": "python:bumped"})
    )
    moved = changed_set(
        _digests(Inventory(estate_vars=bumped, k8s_vars=tmp_path / "none.yml")),
        _digests(REPO_INVENTORY),
        dict.fromkeys(TAGS, ()),
    )
    assert moved.widened == ""
    # `soak` joins every non-empty changed set.
    assert moved.direct == {*RUN_IT, "soak"}
