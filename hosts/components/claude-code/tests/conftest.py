import os
import shutil
import tempfile
from pathlib import Path

import pytest


@pytest.fixture
def private_dir():
    """A scratch tree under the real home, whose ancestors are root's or this user's alone."""
    home = Path(os.path.realpath(Path.home()))
    if not os.access(home, os.W_OK) or any(
        Path(p).stat().st_mode & 0o022 for p in [home, *home.parents]
    ):
        pytest.skip("the home or a parent of it is group- or world-writable")
    old = os.umask(0o022)
    root = Path(tempfile.mkdtemp(prefix="rootq-test-", dir=home))
    os.chmod(root, 0o755)
    yield root
    os.umask(old)
    shutil.rmtree(root, ignore_errors=True)
