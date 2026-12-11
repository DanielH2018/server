"""The time-tagger container karakeep's builder renders, for the tests of how the role drives it."""

from _k8s_render import pod_spec, rendered_role_docs


def tagger_container() -> dict:
    (deployment,) = [
        doc
        for _, _, doc in rendered_role_docs("karakeep")
        if doc["kind"] == "Deployment"
        and doc["metadata"]["name"] == "karakeep-time-tagger"
    ]
    (container,) = pod_spec(deployment)["containers"]
    return container
