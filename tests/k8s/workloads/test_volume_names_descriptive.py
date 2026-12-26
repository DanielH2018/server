"""Every volume mount names a volume its pod declares, and every declared volume is mounted.

A schema check reads each field alone, so it passes a mount with no volume and a volume name
declared twice, and the API server refuses both at apply time. A volume nothing mounts is
accepted: the app writes to its container's own filesystem and loses the data at the next restart.
"""

from _k8s_render import pod_spec, rendered_docs

_MUST_FIND = {"traefik/Deployment/traefik", "sonarr/Deployment/sonarr"}


def volume_problems(pod: dict) -> list[str]:
    """One line per volume name that `pod` mounts undeclared, never mounts, or declares twice."""
    declared = [v["name"] for v in pod.get("volumes") or []]
    mounted = {
        mount["name"]
        for key in ("initContainers", "containers")
        for container in pod.get(key) or []
        for mount in container.get("volumeMounts") or []
    }
    return [
        *(f"{n}: mounted, not declared" for n in sorted(mounted - set(declared))),
        *(f"{n}: declared, not mounted" for n in sorted(set(declared) - mounted)),
        *(
            f"{n}: declared twice"
            for n in sorted(set(declared))
            if declared.count(n) > 1
        ),
    ]


def test_every_mount_resolves_to_a_declared_volume() -> None:
    pods = {
        f"{role}/{doc['kind']}/{doc['metadata']['name']}": pod
        for role, _file, doc in rendered_docs()
        if (pod := pod_spec(doc))
    }
    assert pods.keys() >= _MUST_FIND, sorted(pods)
    problems = {name: p for name, pod in pods.items() if (p := volume_problems(pod))}
    assert not problems, problems


def test_an_undeclared_an_unmounted_and_a_repeated_volume_are_flagged() -> None:
    pod = {
        "initContainers": [{"volumeMounts": [{"name": "typo"}]}],
        "containers": [{"volumeMounts": [{"name": "data"}]}],
        "volumes": [{"name": "data"}, {"name": "data"}, {"name": "orphan"}],
    }
    assert volume_problems(pod) == [
        "typo: mounted, not declared",
        "orphan: declared, not mounted",
        "data: declared twice",
    ]
