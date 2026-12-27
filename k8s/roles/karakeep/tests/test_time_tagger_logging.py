"""The tagger's log level under the deployed environment, and the tags it recognises.

The driver test runs the script's handler setup for real, with loguru, under the environment
the Deployment sets. The script's other imports (`tqdm`, `fire`, `bs4`, `karakeep_python_api`)
are not in this repo's dev group, so the driver stubs them, and its `KarakeepAPI` repeats what
karakeep-python-api 1.9.1's `_configure_logging` does to loguru's handlers.

Run: uv run pytest k8s/roles/karakeep/tests/test_time_tagger_logging.py
"""

import ast
import os
import sys
from pathlib import Path

from _tagger_render import tagger_container
from lib.proc_testing import run

ROLE = Path(__file__).resolve().parents[1]
SCRIPT = ROLE / "files" / "karakeep-time-tagger.py"

# Loaded as `tagger`, so its records are the script's, never the library's.
_DRIVER = """
import runpy, sys, types
from loguru import logger

for name, attr, value in (
    ("fire", "Fire", lambda f: None),
    ("tqdm", "tqdm", lambda it=None, **k: it),
    ("bs4", "BeautifulSoup", object),
):
    stub = types.ModuleType(name)
    setattr(stub, attr, value)
    sys.modules[name] = stub


def library_record(record):
    return (record["name"] or "").startswith("karakeep_python_api")


class KarakeepAPI:
    def __init__(self):
        try:
            logger.remove(0)
        except ValueError:
            pass
        else:
            logger.add(sys.stderr, level="DEBUG", filter=lambda r: not library_record(r))
        logger.add(sys.stderr, level="INFO", filter=library_record)


api = types.ModuleType("karakeep_python_api")
api.KarakeepAPI = KarakeepAPI
sys.modules["karakeep_python_api"] = api

script = runpy.run_path(sys.argv[1], run_name="tagger")
tagger = script["AddTimeToRead"]()
tagger.setup_logging(False)
KarakeepAPI()
bookmark = types.SimpleNamespace(content=types.SimpleNamespace(type="unsupported"))
tagger.extract_content_text(bookmark)
print("driver finished", file=sys.stderr)
"""


def _deployment_env() -> dict[str, str]:
    return {
        var["name"]: var["value"]
        for var in tagger_container()["env"]
        if var["name"].startswith("LOGURU_")
    }


def test_under_the_deployed_env_no_script_debug_line_survives_the_library_setup():
    env = {k: v for k, v in os.environ.items() if not k.startswith("LOGURU_")}
    env |= _deployment_env()
    done = run([sys.executable, "-c", _DRIVER, str(SCRIPT)], env=env)
    assert "driver finished" in done.stderr, done.stderr
    assert "Unsupported content type" not in done.stderr, (
        f"with {_deployment_env() or 'no LOGURU_* env'}, a script DEBUG line reaches stderr "
        "after KarakeepAPI() sets up its logging: the library's logger.remove(0) took the "
        "script's INFO handler and left a DEBUG catch-all"
    )


def test_every_slot_the_estimate_returns_is_a_tag_the_script_recognises():
    """A slot missing from TIME_TAGS reads as no tag at all, so every bookmark in it is
    re-tagged, with an INFO line and an API write, on every run."""
    (tagger,) = [
        n
        for n in ast.parse(SCRIPT.read_text()).body
        if isinstance(n, ast.ClassDef) and n.name == "AddTimeToRead"
    ]
    recognised = next(
        ast.literal_eval(n.value)
        for n in tagger.body
        if isinstance(n, ast.Assign)
        and any(getattr(t, "id", None) == "TIME_TAGS" for t in n.targets)
    )
    (estimate,) = [
        n
        for n in tagger.body
        if isinstance(n, ast.FunctionDef) and n.name == "estimate_reading_time"
    ]
    returned = {
        str(r.value.value)
        for r in ast.walk(estimate)
        if isinstance(r, ast.Return) and isinstance(r.value, ast.Constant)
    }
    assert {"0-5m", "30m+"} <= returned, returned
    assert returned <= set(recognised), (
        f"estimate_reading_time returns {sorted(returned - set(recognised))}, which "
        "TIME_TAGS does not list, so those bookmarks are re-tagged on every run"
    )
