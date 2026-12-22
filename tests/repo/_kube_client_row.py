"""The Kubernetes API client census row: a pod script calls the API through `flux_job_kube`.

The row sits in its own module because `test_census_rows_python.py`, which imports it into
`ROWS`, is at the cap for a test module.
"""

import re

from _row_table import Census, Subject, tracked

CLIENT = "scripts/renderer/job_files/flux_job_kube.py"
_TOKEN_DIR = "kubernetes.io/serviceaccount"
_IMPORT = re.compile(r"^from flux_job_kube import .*\bKube\b", re.MULTILINE)
_OWN_IMAGE = "runs in an image this repo builds, with its own HTTP client"


def _pod_scripts() -> list[Subject]:
    """The scripts a pod runs that read the pod's ServiceAccount token."""
    subjects = [
        Subject(rel)
        for rel in tracked("k8s/roles/*/files/*.py", "scripts/renderer/job_files/*.py")
        if rel != CLIENT
    ]
    return [subject for subject in subjects if _TOKEN_DIR in subject.text]


def _offence(subject: Subject) -> list[str]:
    if _IMPORT.search(subject.text):
        return []
    return [f"reads the ServiceAccount token and imports no `Kube` from {CLIENT}"]


POD_SCRIPTS_SHARE_ONE_KUBE_CLIENT = Census(
    name="pod-scripts-share-one-kube-client",
    reason=(
        "A script with its own API client is a second copy of the bearer header, the timeout, "
        "the error-status read and the JSON parse. Import `Kube` from `flux_job_kube` and ship "
        "`flux_job_kube.py` and `flux_job_connect.py` beside the script. A script that needs "
        "what the client lacks extends the client."
    ),
    files=_pod_scripts,
    offence=_offence,
    red=(
        Subject(
            "a.py", "TOKEN = '/var/run/secrets/kubernetes.io/serviceaccount/token'\n"
        ),
        Subject(
            "b.py",
            "from flux_job_connect import Request, open_url\n"
            "TOKEN = '/var/run/secrets/kubernetes.io/serviceaccount/token'\n"
            "class Kube:\n    pass\n",
        ),
    ),
    green=(
        Subject(
            "a.py",
            "from flux_job_kube import Kube\n"
            "TOKEN = '/var/run/secrets/kubernetes.io/serviceaccount/token'\n",
        ),
    ),
    min_matches=10,
    must_find=frozenset(
        {
            "k8s/roles/failed-pod-reaper/files/failed_pod_reaper.py",
            "k8s/roles/longhorn-reconcile/files/longhorn_reconcile.py",
        }
    ),
    allow={
        "k8s/roles/airflow/files/dags/homelab_warehouse/backup_spend.py": _OWN_IMAGE,
        "k8s/roles/homelab-mcp/files/app.py": _OWN_IMAGE,
        "k8s/roles/netpol-baseline/files/netpol_baseline_verify.py": (
            "asks for PartialObjectMetadata with its own Accept header, because a pods list "
            "returns every env value"
        ),
        "k8s/roles/zot/files/zot_tagger.py": (
            "one client serves the API server and zot, whose replies it reads as bytes and headers"
        ),
        "scripts/renderer/job_files/flux_snapshot.py": (
            "#12955: an edit renames every snapshot Job in the fleet"
        ),
        "scripts/renderer/job_files/soak_reads.py": (
            "one read serves the API server and Prometheus, and sorts errors into transient "
            "and final"
        ),
    },
)
