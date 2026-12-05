"""The landings the operator dismissed from *Needs attention*, kept in one JSON file.

A landing whose open action is an apply by hand cannot show that the apply ran, so the
operator states it from the page. The daemon keeps each dismissal, not the browser, so every
viewer sees it and a restart keeps it. A dismissal changes what the page shows and nothing
else: no landing code reads this file.

The file maps each dismissed landing's key (`deploy_ui_states.Ended.landing`) to the epoch
second it was dismissed.
"""

import json
import os
import threading
from pathlib import Path

from deploy_ui_lib.deploy_ui_reads import Unavailable

FILE_NAME = "dismissed.json"


class Dismissals:
    """The dismissed landings in `path`, read and written under one lock.

    Args:
        path: the JSON file; a missing file holds no dismissal.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def read(self, lasting: set[str] | None) -> tuple[dict[str, float], str]:
        """Each dismissed landing's key and when, and why the file failed, or "".

        A file that cannot be read reads as no dismissal, so every row keeps its flag.

        Args:
            lasting: the landings whose record lasts; each dismissal of another landing is
                dropped. Pass it only from a complete read of the records, because a failed
                one would drop every dismissal, and None otherwise. A prune that cannot be written still answers
                the dismissals it kept, and names the failure.
        """
        with self._lock:
            try:
                found = self._load()
            except Unavailable as exc:
                return {}, str(exc)
            if lasting is None or not found.keys() - lasting:
                return found, ""
            found = {k: at for k, at in found.items() if k in lasting}
            try:
                self._save(found)
            except Unavailable as exc:
                return found, str(exc)
            return found, ""

    def dismiss(self, key: str, at: float) -> None:
        """Store `key` as dismissed at `at`.

        Raises:
            Unavailable: the file cannot be read or written.
        """
        with self._lock:
            self._save({**self._load(), key: at})

    def restore(self, key: str) -> bool:
        """Drop `key`'s dismissal; whether it had one.

        Raises:
            Unavailable: the file cannot be read or written.
        """
        with self._lock:
            found = self._load()
            if key not in found:
                return False
            del found[key]
            self._save(found)
            return True

    def _load(self) -> dict[str, float]:
        try:
            raw = json.loads(self.path.read_text())
            return {str(k): float(at) for k, at in raw.items()}
        except FileNotFoundError:
            return {}
        except (OSError, AttributeError, TypeError, ValueError) as exc:
            raise Unavailable(f"{self.path.name}: {exc}") from exc

    def _save(self, found: dict[str, float]) -> None:
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(found))
            os.replace(tmp, self.path)
        except OSError as exc:
            raise Unavailable(f"{self.path.name} cannot be written: {exc}") from exc
