"""The placeholder render of the published tags, shared by every test module of a run.

`homelab_render.cluster(out, published_tags(), None)` writes the bundle the publish job
renders. It costs about a minute of CPU on a CI runner, and two modules read it: the chained
timeout's check of the published bundle and the landers' deadlines against the rendered soak.
`render_share` builds it when collection finishes, on a worker the k8s render does not take,
so it stays out of both modules' timed phases and is rendered once per run.

Run: uv run pytest tests/repo/suite/test_render_share.py
"""

import tempfile
from pathlib import Path

from deploy_tools.bundle_census import published_tags
from lib.exit_codes import RENDER_OK
from render_share import shared_value
from renderer import homelab_render

# The `render_share` key of the render. The tree is its only input.
SHARE_KEY = ["published_tags_cluster"]


def render() -> dict[str, bytes]:
    """Every file the published tags' cluster render writes, by path relative to its root.

    Raises:
        RuntimeError: the render did not exit `RENDER_OK`.
    """
    with tempfile.TemporaryDirectory() as scratch:
        out = Path(scratch) / "out"
        code = homelab_render.cluster(out, published_tags(), None)
        if code != RENDER_OK:
            raise RuntimeError(f"the published tags' render exited {code}")
        return {
            str(path.relative_to(out)): path.read_bytes()
            for path in out.rglob("*")
            if path.is_file()
        }


def published_files() -> dict[str, bytes]:
    """`render()`'s files, rendered at most once per run, as a copy the caller may edit."""
    return shared_value(SHARE_KEY, render)
