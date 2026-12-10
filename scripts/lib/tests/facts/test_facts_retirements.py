"""The retirement manifest: the names a multi-PR migration retires, and the references left.

The fixtures name invented things (`old-widget`), so the census over the real tree never counts
this module.
"""

import pytest

from lib.facts.retirements import Manifest, census, retirement_advice
from lib.git_testing import commit, init_repo
from lib.repo_paths import REPO

_MANIFEST = "docs/plan/widgets.retirements.yml"


def _manifest(landed: bool = False) -> str:
    return (
        "milestone: Widgets go\n"
        f"landed: {'true' if landed else 'false'}\n"
        "landed_by: 42\n"
        "retires:\n"
        "  - old-widget\n"
        "  - widget_shim\n"
    )


def _places(repo):
    (left,) = census(repo)
    return left.places


def test_a_landed_migration_leaves_no_reference_to_what_it_retired():
    found = census(REPO)
    assert "Python builders for the cluster render" in {
        left.manifest.milestone for left in found
    }
    leftovers = {
        left.manifest.path: {name: refs for name, refs in left.places.items() if refs}
        for left in found
        if left.manifest.landed and left.total
    }
    assert not leftovers, (
        f"a landed migration still has references to what it retired: {leftovers}"
    )


def test_each_reference_in_a_file_or_a_path_is_flagged(tmp_path):
    repo = init_repo(tmp_path)
    commit(
        repo,
        "slices",
        **{
            _MANIFEST: _manifest(),
            "k8s/templates/old-widget.yaml.j2": "kind: Service\n",
            "scripts/render.py": "import widget_shim\n\nTEMPLATE = 'old-widget.yaml.j2'\n",
            "docs/howto.md": "Edit `old-widget` first.\n",
        },
    )
    assert _places(repo) == {
        "old-widget": [
            "k8s/templates/old-widget.yaml.j2",
            "docs/howto.md:1",
            "scripts/render.py:3",
        ],
        "widget_shim": ["scripts/render.py:1"],
    }


def test_history_generated_text_and_longer_names_are_clean(tmp_path):
    repo = init_repo(tmp_path)
    commit(
        repo,
        "history",
        **{
            _MANIFEST: _manifest(),
            "docs/adr/0001-widgets.md": "We retire `old-widget`.\n",
            "docs/archive/plan.md": "`widget_shim` went first.\n",
            "docs/reference/scripts.md": "`widget_shim` is a script.\n",
            "docs/howto.md": (
                "**HISTORY — `old-widget` served until 2026-12.**\n\n"
                "<!-- generated_from: x -->\n`widget_shim`\n<!-- /generated_from -->\n"
            ),
            "scripts/render.py": "import widget_shim_v2\nNAME = 'old-widgets'\n",
        },
    )
    assert _places(repo) == {"old-widget": [], "widget_shim": []}


def test_advice_counts_each_name_until_the_last_slice_lands(tmp_path):
    repo = init_repo(tmp_path)
    commit(repo, "slice", **{_MANIFEST: _manifest(), "a.py": "import widget_shim\n"})
    assert retirement_advice(repo) == (
        "retired names: 1 references left to what 'Widgets go' retires "
        f"({_MANIFEST}; advice until #42 sets `landed: true`): old-widget 0, widget_shim 1"
    )
    commit(repo, "last slice", **{_MANIFEST: _manifest(landed=True)})
    assert "landed, so each one fails" in retirement_advice(repo)
    commit(repo, "cleanup", **{"a.py": None})
    assert retirement_advice(repo) == ""


@pytest.mark.parametrize(
    "text",
    [
        "milestone: Widgets go\nlanded: false\nretires: [old-widget]\n",
        "milestone: Widgets go\nlanded: 'no'\nlanded_by: 42\nretires: [old-widget]\n",
        "milestone: Widgets go\nlanded: false\nlanded_by: 42\nretires: []\n",
        "milestone: Widgets go\nlanded: false\nlanded_by: 42\nretires: [a-b, a-b]\n",
    ],
)
def test_a_malformed_manifest_is_refused(text):
    with pytest.raises(ValueError, match=_MANIFEST):
        Manifest.parse(_MANIFEST, text)
