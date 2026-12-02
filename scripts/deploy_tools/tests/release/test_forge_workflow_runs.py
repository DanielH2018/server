import json

import pytest

from deploy_tools import forge


def _github(runs: list) -> forge.GitHub:
    def transport(method, url, headers):
        body = {"total_count": len(runs), "workflow_runs": runs}
        return forge.Response(200, body=json.dumps(body).encode())

    return forge.GitHub(transport, lambda: "token")


def test_a_workflow_run_that_is_not_an_object_is_a_forge_error():
    with pytest.raises(forge.ForgeError, match=r"promote\.yml runs: a workflow run"):
        _github([8]).runs("promote.yml", "in_progress")


def _answering(body: object) -> forge.GitHub:
    def transport(method, url, headers):
        return forge.Response(200, body=json.dumps(body).encode())

    return forge.GitHub(transport, lambda: "token")


@pytest.mark.parametrize(
    ("body", "read", "message"),
    [
        ({"jobs": [8]}, lambda g: g.run_jobs(7), r"run 7 jobs: jobs\[0\]"),
        ([8], lambda g: g.commit_pulls("abc"), r"pull requests for abc: pulls\[0\]"),
        (
            [8],
            lambda g: g.package_versions(),
            r"package versions page 1: versions\[0\]",
        ),
    ],
    ids=["run_jobs", "commit_pulls", "package_versions"],
)
def test_a_listed_entry_that_is_not_an_object_is_a_forge_error(body, read, message):
    with pytest.raises(forge.ForgeError, match=message):
        read(_answering(body))
