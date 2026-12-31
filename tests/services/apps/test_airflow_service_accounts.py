"""Each Airflow Deployment names a ServiceAccount that exists.

A Deployment that stops naming its account keeps the old name in the cluster, so its next pod is
refused once that account is gone.
"""

from _k8s_render import pod_spec, rendered_role_docs


def test_every_airflow_program_names_an_account_that_exists():
    docs = [doc for _, _, doc in rendered_role_docs("airflow")]
    accounts = {
        doc["metadata"]["name"] for doc in docs if doc["kind"] == "ServiceAccount"
    }
    named = {
        doc["metadata"]["name"]: pod_spec(doc).get("serviceAccountName")
        for doc in docs
        if doc["kind"] == "Deployment" and doc["metadata"]["name"] != "airflow-postgres"
    }

    assert named == {"airflow": "default", "airflow-scheduler": "airflow-scheduler"}
    assert set(named.values()) <= accounts | {"default"}
