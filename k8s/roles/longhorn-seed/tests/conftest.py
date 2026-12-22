"""Binds `seed_backup` for the job script, which imports it by bare name.

The ConfigMap mounts `scripts/lib/longhorn_lib/seed_backup.py` beside `longhorn_seed.py`. One
module object under both names reproduces that layout without a second copy.
"""

import importlib
import sys

sys.modules["seed_backup"] = importlib.import_module("lib.longhorn_lib.seed_backup")
