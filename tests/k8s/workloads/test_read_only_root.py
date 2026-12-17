"""A container's root filesystem is read-only unless its call site says why not.

`scripts/renderer/builders/workload.py:root_filesystem` sets `readOnlyRootFilesystem: true` by
default. `writable_root="<reason>"` is the only way to set it false, and the reason must be a
phrase of two or more words.
"""

import pytest

from lib.git import tracked_matching
from lib.repo_paths import BUILDER_FILE, K8S_ROLES, REPO, SCRIPTS, builder_files
from renderer.builders.workload import root_filesystem

# Call sites that have not been tried read-only. Lower it as each container is moved to
# read-only; raising it needs a reason a container cannot run read-only.
UNTRIED = 'writable_root="not tried read-only"'
UNTRIED_CEILING = 0


def test_a_container_without_a_reason_is_read_only():
    assert root_filesystem() == {"readOnlyRootFilesystem": True}


def test_a_writable_root_with_a_reason_is_clean():
    assert root_filesystem("s6-overlay writes /run") == {
        "readOnlyRootFilesystem": False
    }


@pytest.mark.parametrize("reason", ["", "true", "untested"])
def test_a_writable_root_without_a_reason_is_flagged(reason):
    with pytest.raises(ValueError, match="two or more words"):
        root_filesystem(reason)


def test_untried_writable_roots_only_shrink():
    count = sum(
        path.read_text().count(UNTRIED)
        for path in tracked_matching(REPO, "k8s/**/*.j2")
    )
    count += sum(
        path.read_text().count(UNTRIED)
        for builder in K8S_ROLES.glob(f"*/{BUILDER_FILE}")
        for path in builder_files(builder.parent)
    )
    count += sum(
        path.read_text().count(UNTRIED)
        for path in (SCRIPTS / "renderer" / "builders").glob("*.py")
    )
    assert count <= UNTRIED_CEILING, (
        f"{count} call sites pass {UNTRIED}, over the ceiling of {UNTRIED_CEILING}. A new "
        "container starts read-only; give writable_root the reason it cannot."
    )
    assert count == UNTRIED_CEILING, (
        f"{count} call sites pass {UNTRIED}; lower UNTRIED_CEILING to {count}."
    )
