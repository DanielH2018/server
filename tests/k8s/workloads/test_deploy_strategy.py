"""A Deployment is `Recreate` exactly when it mounts a ReadWriteOnce claim.

`strategy: Recreate` stops the old pod before starting the new one, so each deploy of that
workload has a downtime gap. A `RollingUpdate` starts the new pod first, and on a
ReadWriteOnce claim that either leaves it Pending on the other node or runs two writers
against one volume. So the claim decides the strategy, in both directions. The field comes
from `workload.spec_shell` in `scripts/renderer/builders/workload.py`, whose `strategy`
argument has no default, and the `builder-workload-shell-comes-from-workload` census row
refuses a hand-written `strategy`. A workload that stops first for another reason as well as
its claim says so at that call.

The exceptions below stop first although they mount no such claim.

Rendering goes through validate.render_lib.k8s' own machinery (via _k8s_render), so this
cannot drift from what that validator considers a renderable manifest.
"""

from _k8s_render import rendered_docs

# Adding an entry means a deploy of this service has a downtime gap no volume asks for.
_RECREATE_WITHOUT_A_CLAIM = {
    (
        "airflow",
        "airflow-scheduler",
    ): "its init container runs `airflow db migrate`; a second scheduler would run beside the migration",
    (
        "flux",
        "source-controller",
    ): "upstream's own strategy, kept: it holds the artifact store on an emptyDir and serves it "
    "to kustomize-controller, so two pods would each serve a different store",
    ("nut", "nut"): "raw USB device plus a loopback hostPort, both node-exclusive",
    (
        "monitor-bridge",
        "monitor-bridge",
    ): "grace-cycle and hysteresis streaks are in-process",
    ("autofix-bridge", "autofix-bridge"): "candidate-grace streaks are in-process",
}

_SINGLE_NODE_MODES = {"ReadWriteOnce", "ReadWriteOncePod"}


def strategy_problems(docs, exceptions) -> list[str]:
    """Each Deployment in `docs` whose strategy its claims do not call for, one line apiece.

    `docs` is `(role, template, doc)` rows. A claim no row renders is a problem, because its
    access mode cannot be judged. `exceptions` maps `(role, name)` to the reason a Deployment
    with no ReadWriteOnce claim is `Recreate`; an entry that excuses nothing is a problem.
    """
    rows = list(docs)
    modes = {
        (doc["metadata"].get("namespace"), doc["metadata"]["name"]): set(
            doc["spec"]["accessModes"]
        )
        for _role, _tpl, doc in rows
        if doc.get("kind") == "PersistentVolumeClaim"
    }
    problems, excused = [], set()
    for role, _tpl, doc in rows:
        if doc.get("kind") != "Deployment":
            continue
        name, namespace = doc["metadata"]["name"], doc["metadata"].get("namespace")
        where = f"{role}/{name}"
        claims = [
            volume["persistentVolumeClaim"]["claimName"]
            for volume in doc["spec"]["template"]["spec"].get("volumes", [])
            if "persistentVolumeClaim" in volume
        ]
        unrendered = [c for c in claims if (namespace, c) not in modes]
        if unrendered:
            problems.append(f"{where}: no role renders its claim {unrendered}")
            continue
        single = [c for c in claims if modes[namespace, c] & _SINGLE_NODE_MODES]
        recreate = doc["spec"].get("strategy", {}).get("type") == "Recreate"
        if single and not recreate:
            problems.append(
                f"{where}: overlaps two pods on the ReadWriteOnce claim {single}; "
                "make it Recreate"
            )
        elif recreate and not single:
            if (role, name) in exceptions:
                excused.add((role, name))
            else:
                problems.append(
                    f"{where}: Recreate with no ReadWriteOnce claim; make it "
                    "RollingUpdate, or add it to _RECREATE_WITHOUT_A_CLAIM with a reason"
                )
    problems += [
        f"{role}/{name}: the exception excuses nothing; remove it"
        for role, name in sorted(set(exceptions) - excused)
    ]
    return problems


def test_every_deployment_is_recreate_exactly_when_its_claims_call_for_it():
    problems = strategy_problems(rendered_docs(), _RECREATE_WITHOUT_A_CLAIM)
    assert not problems, "\n".join(problems)


def _claim(name, mode):
    return {
        "kind": "PersistentVolumeClaim",
        "metadata": {"name": name, "namespace": "ns"},
        "spec": {"accessModes": [mode]},
    }


def _deployment(name, strategy, *claims):
    return {
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": "ns"},
        "spec": {
            "strategy": {"type": strategy},
            "template": {
                "spec": {
                    "volumes": [
                        {"name": c, "persistentVolumeClaim": {"claimName": c}}
                        for c in claims
                    ]
                }
            },
        },
    }


def _problems(*docs, exceptions=()):
    rows = [("r", "t", doc) for doc in docs]
    return strategy_problems(rows, {("r", name): "why" for name in exceptions})


def test_a_strategy_that_matches_the_claims_is_clean():
    assert not _problems(
        _claim("one", "ReadWriteOnce"),
        _claim("many", "ReadWriteMany"),
        _deployment("stops-first", "Recreate", "one"),
        _deployment("rolls", "RollingUpdate", "many"),
        _deployment("excused", "Recreate"),
        exceptions=["excused"],
    )


def test_an_overlapping_update_on_a_single_node_claim_is_flagged():
    (problem,) = _problems(
        _claim("one", "ReadWriteOnce"), _deployment("app", "RollingUpdate", "one")
    )
    assert problem.startswith("r/app: overlaps two pods")


def test_a_recreate_with_no_single_node_claim_is_flagged():
    (problem,) = _problems(
        _claim("many", "ReadWriteMany"), _deployment("app", "Recreate", "many")
    )
    assert problem.startswith("r/app: Recreate with no ReadWriteOnce claim")


def test_an_exception_that_excuses_nothing_is_flagged():
    problems = _problems(
        _claim("one", "ReadWriteOnce"),
        _deployment("app", "Recreate", "one"),
        exceptions=["app", "gone"],
    )
    assert problems == [
        "r/app: the exception excuses nothing; remove it",
        "r/gone: the exception excuses nothing; remove it",
    ]


def test_a_claim_no_role_renders_is_flagged():
    (problem,) = _problems(_deployment("app", "Recreate", "elsewhere"))
    assert problem == "r/app: no role renders its claim ['elsewhere']"
