"""The census row that no Flux verify script carries its own `Failed` class or argparse `main`.

`test_census_rows_roles.py`, which imports it into `ROWS`, is at the cap for a test module.
"""

import re

from _row_table import Census, Subject, tracked

# What `flux_job_verify` owns, written into a verify script of its own.
_OWN_MAIN = (
    (re.compile(r"class Failed\b"), "defines its own Failed"),
    (re.compile(r"(?:import|from) argparse\b"), "imports argparse"),
)


def _own_main(subject: Subject) -> list[str]:
    """Each line that defines `Failed` or imports argparse, ignoring a comment."""
    return [
        f"line {n} {what}"
        for n, line in enumerate(subject.text.splitlines(), 1)
        for pattern, what in _OWN_MAIN
        if pattern.match(line.split("#", 1)[0])
    ]


VERIFY_SCRIPTS_USE_FLUX_JOB_VERIFY = Census(
    name="verify-scripts-report-through-flux-job-verify",
    reason=(
        "A Flux verify Job's script raises `flux_job_verify.Failed` and calls "
        "`flux_job_verify.main` from its `__main__` block, which parses the arguments, maps "
        "`Failed` to exit 1 and prefixes each line with the Job's name (#10889). A script "
        "with its own `Failed` class or argparse `main` is a copy of that module. Import both "
        "from it, and add `flux_job_verify.py` to the Job's ConfigMap."
    ),
    # appsec_verify.py is a job the crowdsec-jobs sidecar runs, not a Flux verify Job.
    files=lambda: [
        rel
        for rel in tracked("k8s/roles/*/files/*verify*.py")
        if rel != "k8s/roles/crowdsec/files/appsec_verify.py"
    ],
    offence=_own_main,
    red=(
        Subject("a_verify.py", "class Failed(Exception):\n    pass\n"),
        Subject("b_verify.py", "import argparse\n"),
        Subject("verify_c.py", "from argparse import ArgumentParser\n"),
    ),
    green=(
        Subject(
            "a_verify.py",
            "from flux_job_verify import Failed, main\n"
            "# class Failed(Exception) lives in flux_job_verify\n",
        ),
    ),
    min_matches=11,
    must_find=frozenset(
        {
            "k8s/roles/media-volume/files/media_volume_verify.py",
            "k8s/roles/crowdsec/files/crowdsec_verify.py",
            "k8s/roles/tdarr/files/tdarr_verify.py",
        }
    ),
)
