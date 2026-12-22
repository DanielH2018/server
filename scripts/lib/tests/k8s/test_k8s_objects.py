from lib.k8s_objects import K8sObject


def test_an_object_reads_its_metadata_and_a_missing_field_as_empty():
    obj = K8sObject.from_item(
        {
            "kind": "Volume",
            "metadata": {
                "name": "pvc-a",
                "namespace": "longhorn-system",
                "labels": None,
            },
        }
    )
    assert (obj.kind, obj.name, obj.namespace) == ("Volume", "pvc-a", "longhorn-system")
    assert (obj.labels, obj.annotations, obj.status, obj.conditions) == ({}, {}, {}, {})
    assert obj.spec == {}


def test_an_object_carries_its_spec_unparsed():
    spec = {"template": {"spec": {"containers": []}}}
    assert K8sObject.from_item({"kind": "Deployment", "spec": spec}).spec == spec
