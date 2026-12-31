"""D5.1a3's Job census, over fixture Jobs of each kind and over the live publish bundle.

Each red fixture is a compliant Job with one rule broken, and the test asserts that exactly
that row fires, so a row that silently stopped matching fails its own pair. The live test also
asserts which directories the census read: a walk that reached nothing would otherwise pass.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_job_census.py
"""

import copy

import pytest
from _published_render import published_files
from _job_census import (
    HELPER,
    JOB_KIND,
    RERUN_SAFE,
    load,
    problems,
    script_offence,
)

from deploy_tools.bundle_census import published_tags
from renderer.renderer_lib.bundle import SHARED_KINDS
from renderer.renderer_lib.digest8 import configmap_digest8, job_spec_digest8

SCRIPTS = "sonarr-seed-scripts"
THIS_TEST = (
    "scripts/renderer/tests/manifests/test_renderer_job_census.py"
    "::test_a_compliant_job_of_each_kind_is_clean"
)
DIRECTORY = {
    "snapshot": "sonarr-snapshot",
    "prepull": "sonarr-prepull",
    "precheck": "sonarr-precheck",
    "soak": "soak",
    "verify": "sonarr-verify",
    "mutation": "sonarr-verify",
}
BACKOFF = {
    "snapshot": 1,
    "prepull": 3,
    "precheck": 0,
    "soak": 0,
    "verify": 0,
    "mutation": 2,
}
THROUGH_HELPER = (
    "import json\nimport re\n\nfrom flux_job_connect import Request, open_url\n\n"
    "request = Request('http://sonarr.media.svc:8989/ping')\n"
    "with open_url(request, timeout=10) as r:\n"
    "    json.loads(r.read())\n"
    "re.compile('ok')\n"
)
RUN = ["python3", "/scripts/run.py"]


def _named(job: dict) -> dict:
    job["metadata"]["name"] = f"{job['metadata']['name']}-{job_spec_digest8(job)}"
    return job


def _configmap(script: str = THROUGH_HELPER, helper: str | None = None) -> dict:
    """The Job's script ConfigMap, named by its digest; `helper=""` leaves the copy out."""
    data = {"run.py": script}
    if helper != "":
        data[HELPER.name] = helper or HELPER.read_text()
    configmap = {"kind": "ConfigMap", "metadata": {"name": SCRIPTS}, "data": data}
    configmap["metadata"]["name"] = f"{SCRIPTS}-{configmap_digest8(configmap)}"
    return configmap


def _job(kind: str, configmap: dict | None = None, command=RUN) -> dict:
    """A Job of `kind` that runs `configmap`'s `run.py` and passes every row."""
    configmap = configmap or _configmap()
    annotations = {JOB_KIND: kind}
    if kind == "mutation":
        annotations[RERUN_SAFE] = THIS_TEST
    container = {
        "name": "run",
        "image": "python",
        "command": command,
        "volumeMounts": [{"name": "scripts", "mountPath": "/scripts"}],
    }
    return _named(
        {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": f"sonarr-{kind}", "annotations": annotations},
            "spec": {
                "backoffLimit": BACKOFF[kind],
                "template": {
                    "spec": {
                        "restartPolicy": "Never",
                        "containers": [container],
                        "volumes": [
                            {
                                "name": "scripts",
                                "configMap": {"name": configmap["metadata"]["name"]},
                            }
                        ],
                    }
                },
            },
        }
    )


def _bundle(job: dict, directory: str, configmap: dict | None = None) -> dict:
    return {directory: [job, configmap or _configmap()]}


def _verify(**configmap) -> dict:
    """A verify Job's bundle whose script ConfigMap is `_configmap(**configmap)`."""
    built = _configmap(**configmap)
    return _bundle(_job("verify", built), "sonarr-verify", built)


def _rows(bundle: dict) -> set[str]:
    """The rows the bundle fails."""
    return {line.split(":", 1)[0] for line in problems(bundle)}


@pytest.mark.parametrize("kind", sorted(DIRECTORY))
def test_a_compliant_job_of_each_kind_is_clean(kind):
    assert problems(_bundle(_job(kind), DIRECTORY[kind])) == []


@pytest.mark.parametrize(
    ("kind", "change", "row"),
    [
        pytest.param(
            "snapshot",
            lambda j: j["spec"].update(ttlSecondsAfterFinished=86400),
            "ttl",
            id="ttl",
        ),
        pytest.param(
            "mutation",
            lambda j: j["metadata"]["annotations"].pop(RERUN_SAFE),
            "rerun-safe",
            id="mutation-without-rerun-safe",
        ),
        pytest.param(
            "mutation",
            lambda j: j["metadata"]["annotations"].update(
                {RERUN_SAFE: THIS_TEST + "_gone"}
            ),
            "rerun-safe",
            id="rerun-safe-naming-no-test",
        ),
        pytest.param(
            "mutation",
            lambda j: j["spec"].pop("backoffLimit"),
            "backoff",
            id="no-backoff-limit",
        ),
        pytest.param(
            "verify",
            lambda j: j["spec"].update(backoffLimit=1),
            "backoff",
            id="verify-that-retries",
        ),
        pytest.param(
            "precheck",
            lambda j: j["spec"].update(backoffLimit=1),
            "backoff",
            id="precheck-that-retries",
        ),
        pytest.param(
            "verify",
            lambda j: j["metadata"]["annotations"].pop(JOB_KIND),
            "kind",
            id="no-kind-annotation",
        ),
        pytest.param(
            "verify",
            lambda j: j["spec"]["template"].update(env="${domain}"),
            "name",
            id="placeholder-in-the-spec",
        ),
    ],
)
def test_a_job_that_breaks_one_rule_is_flagged_by_that_row_alone(kind, change, row):
    job = copy.deepcopy(_job(kind))
    job["metadata"]["name"] = f"sonarr-{kind}"
    change(job)
    assert _rows(_bundle(_named(job), DIRECTORY[kind])) == {row}


def test_a_name_without_its_spec_digest_is_flagged():
    job = _job("verify")
    job["spec"]["template"]["spec"]["activeDeadlineSeconds"] = 300
    assert _rows(_bundle(job, "sonarr-verify")) == {"name"}


@pytest.mark.parametrize("directory", ["sonarr", "sonarr-deferred", "cluster-vars"])
def test_a_job_outside_a_job_directory_is_flagged(directory):
    assert _rows(_bundle(_job("verify"), directory)) == {"kind"}


@pytest.mark.parametrize(
    "script",
    [
        "import urllib.request\n\nurllib.request.urlopen('http://sonarr:8989/ping')\n",
        "from urllib.request import urlopen\n\nurlopen('http://sonarr:8989/ping')\n",
        "import urllib.request\n\nurllib.request.urlretrieve('http://sonarr:8989/')\n",
        "import http.client\n\nhttp.client.HTTPConnection('sonarr', 8989).request('GET', '/')\n",
        "import socket\n\nsocket.create_connection(('sonarr', 8989))\n",
        "import asyncio\n\nasyncio.run(asyncio.open_connection('sonarr', 8989))\n",
        "import importlib\n\nimportlib.import_module('socket')\n",
        "import ftplib\n\nftplib.FTP('sonarr')\n",
        "import os\n\nos.system('curl http://sonarr:8989/ping')\n",
        "import flux_job_connect\n\nflux_job_connect.urllib.request.urlopen('http://x')\n",
        "exec('import socket')\n",
    ],
)
def test_a_script_that_connects_without_the_helper_is_flagged(script):
    assert _rows(_verify(script=script)) == {"helper"}


def _uses(script):
    "What `script_offence` reports the script `run.py` as using, one entry per rule that fired."
    return [
        offence.removeprefix("run.py uses ").split(";")[0]
        for offence in script_offence("run.py", script)
    ]


@pytest.mark.parametrize(
    ("script", "uses"),
    [
        pytest.param(
            "import flux_job_connect as f\n\nf.open_url.__globals__['urllib'].request\n",
            [".__globals__"],
            id="helper-function-globals",
        ),
        pytest.param(
            "import flux_job_connect as f\n\nf.urllib\n",
            [".urllib", "f.urllib"],
            id="module-through-the-helper",
        ),
        pytest.param(
            "from flux_job_connect import urllib\n",
            ["flux_job_connect.urllib"],
            id="module-imported-from-the-helper",
        ),
        pytest.param(
            "from flux_job_connect import open_url\n\ngetattr(open_url, '__globals__')\n",
            ["'__globals__'"],
            id="dunder-by-string",
        ),
        pytest.param(
            "import urllib.error\n\nurllib.request\n",
            ["urllib.request"],
            id="submodule-through-urllib-error",
        ),
        pytest.param(
            "import urllib.error\n\nu = urllib\nu.request\n",
            ["urllib as a value"],
            id="urllib-aliased",
        ),
        pytest.param(
            "def read(x):\n    return x.request.socket.socket()\n",
            [".socket"],
            id="socket-as-an-attribute",
        ),
        pytest.param(
            "import sys\n\nsys._getframe().f_globals\n",
            ["_getframe", "f_globals"],
            id="frame-globals",
        ),
        pytest.param(
            "import sys\n\nsys.exc_info()[2].tb_frame\n",
            ["tb_frame"],
            id="traceback-frame",
        ),
        pytest.param(
            "import dataclasses\n\ndataclasses.inspect.importlib.import_module('socket')"
            ".socket().connect(('x', 80))\n",
            [".socket", "import_module"],
            id="re-export-chain-ending-in-import-module",
        ),
        pytest.param(
            "import dataclasses\ndataclasses.inspect.importlib.import_module('x')\n",
            ["import_module"],
            id="import-module-alone",
        ),
    ],
)
def test_script_offence_names_the_one_rule_that_caught_the_script(script, uses):
    assert _uses(script) == uses


def test_a_changed_copy_of_the_helper_is_flagged():
    helper = HELPER.read_text().replace("RETRY_SECONDS = 60", "RETRY_SECONDS = 0")
    assert _rows(_verify(helper=helper)) == {"helper"}


@pytest.mark.parametrize(
    "command",
    [
        ["python3", "-c", "import urllib.request"],
        ["python3", "-m", "run"],
        ["sh", "/scripts/run.sh"],
        ["python3", "/scripts/run"],
        None,
    ],
)
def test_a_container_that_runs_no_mounted_script_is_flagged(command):
    assert _rows(_bundle(_job("verify", command=command), "sonarr-verify")) == {
        "delivery"
    }


def test_a_script_path_outside_the_mounted_configmap_is_flagged():
    job = _job("verify", command=["python3", "/scripts/other.py"])
    assert _rows(_bundle(job, "sonarr-verify")) == {"delivery"}


def test_a_script_configmap_named_without_its_digest_is_flagged():
    configmap = _configmap()
    configmap["metadata"]["name"] = SCRIPTS
    bundle = _bundle(_job("verify", configmap), "sonarr-verify", configmap)
    assert _rows(bundle) == {"name"}


def test_a_mounted_configmap_the_directory_lacks_is_flagged():
    assert _rows({"sonarr-verify": [_job("verify")]}) == {"delivery", "helper"}


@pytest.fixture
def live_bundle(tmp_path):
    """The publish bundle of every published tag and shared kind, as the render job writes it."""
    for name, content in published_files().items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return published_tags(), load(tmp_path)


def test_the_live_bundle_passes_every_row(live_bundle):
    tags, bundle = live_bundle
    assert problems(bundle) == []
    assert set(tags) | SHARED_KINDS <= bundle.keys()
    assert {"bento-pdf", "cluster-vars", "soak"} <= bundle.keys()
    assert any(doc["kind"] == "Job" for doc in bundle["soak"]), "the soak Job is gone"
    for verify in ("sonarr-verify", "lidarr-verify", "netpol-baseline-verify"):
        assert any(doc["kind"] == "Job" for doc in bundle[verify]), (
            f"{verify} has no Job"
        )
    assert all(bundle[tag] for tag in tags), "a tag directory parsed to no documents"
