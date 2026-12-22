"""Puts `seed_backup.py`'s directory on `sys.path` for the job script, which imports it by bare name.

The ConfigMap mounts `scripts/lib/longhorn_lib/seed_backup.py` beside `longhorn_seed.py`. A
path entry, unlike an import here, leaves a missing module to fail only the test modules that
import the script.
"""

import sys

from lib.repo_paths import SCRIPTS

sys.path.insert(0, str(SCRIPTS / "lib" / "longhorn_lib"))
