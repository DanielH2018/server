"""What each test module costs on a CI runner, in seconds.

`pytest_shard.py` packs the legs by it, and `tests/heavy_first.py` orders a run's modules by it.
The table is CI's own measurement: `shard_weight_gate.py` writes it, and `lib/suite_tables.py`
keeps it outside git.
"""

import json
import posixpath
import statistics
from collections.abc import Iterable
from pathlib import Path

from lib import suite_tables

PATH = suite_tables.weights_path()


def load(path: Path = PATH) -> dict[str, float]:
    """The table at `path`, or an empty one when it is missing or is no such table.

    With no weights every module costs the same, so the split is even by count.
    """
    try:
        return {k: float(v) for k, v in json.loads(path.read_bytes()).items()}
    except OSError, ValueError, TypeError, AttributeError:
        return {}


def packing_seconds(
    files: Iterable[str], weights: dict[str, float]
) -> dict[str, float]:
    """The test seconds each of `files` is packed at.

    A file `weights` lists takes its row. Any other takes the median of the rows in its own
    directory, or of every row when its directory has none.
    """
    by_directory: dict[str, list[float]] = {}
    for module, seconds in weights.items():
        by_directory.setdefault(posixpath.dirname(module), []).append(seconds)
    medians = {d: statistics.median(rows) for d, rows in by_directory.items()}
    fallback = statistics.median(weights.values()) if weights else 1.0
    return {
        f: weights.get(f, medians.get(posixpath.dirname(f), fallback)) for f in files
    }
