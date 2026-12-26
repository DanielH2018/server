"""A container's root filesystem is read-only unless its call site says why not.

`scripts/renderer/builders/workload.py:root_filesystem` sets `readOnlyRootFilesystem: true` by
default. `writable_root="<reason>"` is the only way to set it false, and the reason must be a
phrase of two or more words.
"""

import pytest

from renderer.builders.workload import root_filesystem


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
