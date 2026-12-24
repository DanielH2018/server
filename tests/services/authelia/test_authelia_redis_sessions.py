"""Authelia's sessions live in redis, and the store keeps them across its own restart.

Without a `session.redis` block Authelia's provider is IN-MEMORY — v4.39.21's own
`config.template.yml` says "Memory is the provider unless redis is defined" — so every roll of
the Deployment destroys every session, remember-me ones included. That is not visible from a
green deploy, a healthy pod or a 302: the pod is Ready either way and the redirect fires in the
forward-auth middleware before the backend is reached.

The invariants, checked against the real rendered manifests behind a non-vacuity assertion:

- **The provider is redis, addressed at the Service name.** A `session.redis` block that points
  somewhere else fails at startup rather than at render.
- **The three ports agree at 6379.** The containerPort, the Service port and the
  NetworkPolicy's port are written in three files across two roles. Any two of them agreeing is
  not enough — a policy on the wrong port renders, applies, and silently drops the traffic.
- **`authelia-redis` restarts on its own Secret only.** Its pod names no ConfigMap or
  Secret but `authelia-redis`. Its `checksum/restart` then moves when the redis
  password or redis.conf does, and never on a portal config change, which would roll
  the session store, and stop sign-in while the new pod starts, several times a day.
- **The store persists.** The data volume is a claim the redis group can write, the config
  saves it, and a failed save refuses no write.
- **A damaged dump never blocks sign-in.** The init container renames a dump redis would exit
  on, and keeps every other one.
"""

import pytest
from _k8s_render import rendered_docs
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_objects import K8sObject
from lib.proc_testing import fake_bin, run
from renderer.renderer_lib.restart import pod_references, pod_template

REDIS_PORT = 6379
REDIS_SERVICE = "authelia-redis"


def sessions_are_stored_in_redis(session):
    """True when the session provider is redis and points at the in-cluster Service."""
    redis = session.get("redis") or {}
    return redis.get("host") == REDIS_SERVICE and redis.get("port") == REDIS_PORT


def redis_reads_only_its_own_secret(references):
    """True when the redis pod names the `authelia-redis` Secret and nothing else."""
    return set(references) == {("Secret", REDIS_SERVICE)}


GOOD_SESSION: dict[str, object] = {
    "secret": "x",
    "redis": {"host": REDIS_SERVICE, "port": REDIS_PORT, "database_index": 0},
}


def test_a_redis_backed_session_is_clean():
    assert sessions_are_stored_in_redis(GOOD_SESSION)


def test_a_session_with_no_redis_block_is_flagged():
    """The state this setup exists to prevent: the provider silently falls back to memory."""
    assert not sessions_are_stored_in_redis({"secret": "x"})


def test_a_redis_block_on_the_wrong_port_is_flagged():
    assert not sessions_are_stored_in_redis(
        {**GOOD_SESSION, "redis": {"host": REDIS_SERVICE, "port": 6380}}
    )


def test_a_redis_pod_reading_only_its_secret_is_clean():
    assert redis_reads_only_its_own_secret({("Secret", REDIS_SERVICE)})


def test_a_redis_pod_reading_the_portal_config_is_flagged():
    assert not redis_reads_only_its_own_secret(
        {("Secret", REDIS_SERVICE), ("Secret", "authelia-config")}
    )


@pytest.fixture(scope="module")
def authelia_session():
    for role, _tpl, doc in rendered_docs():
        if role != "authelia" or doc.get("kind") != "Secret":
            continue
        if (doc.get("metadata") or {}).get("name") != "authelia-config":
            continue
        raw = (doc.get("stringData") or {}).get("configuration.yml")
        config: dict = as_object(
            yaml_fast.safe_load(raw or "") or {}, "configuration.yml"
        )
        session = config.get("session")
        assert session, (
            "the rendered Authelia config carries no session block, so the rule below would "
            "assert over an empty mapping"
        )
        return session
    pytest.fail("no rendered authelia-config Secret")


@pytest.fixture(scope="module")
def redis_ports():
    """The containerPort, Service port and NetworkPolicy port, from the rendered manifests."""
    found: dict[str, int] = {}
    for _role, _tpl, doc in rendered_docs():
        name = (doc.get("metadata") or {}).get("name")
        if name != REDIS_SERVICE:
            continue
        kind = doc.get("kind")
        if kind == "Deployment":
            containers = doc["spec"]["template"]["spec"]["containers"]
            found["container"] = containers[0]["ports"][0]["containerPort"]
        elif kind == "Service":
            found["service"] = doc["spec"]["ports"][0]["port"]
        elif kind == "NetworkPolicy":
            rules = doc["spec"]["ingress"][0]
            found["networkpolicy"] = rules["ports"][0]["port"]
    missing = {"container", "service", "networkpolicy"} - set(found)
    assert not missing, (
        f"the render produced no {sorted(missing)} for {REDIS_SERVICE}, so a port comparison "
        f"below would pass over an empty set"
    )
    return found


def test_the_rendered_session_provider_is_redis(authelia_session):
    assert sessions_are_stored_in_redis(authelia_session), (
        f"Authelia's session provider must be the in-cluster redis; got "
        f"{authelia_session.get('redis')!r}. With no redis block the provider is in-memory and "
        f"every rollout logs the fleet out"
    )


def test_the_rendered_redis_ports_agree(redis_ports):
    assert set(redis_ports.values()) == {REDIS_PORT}, (
        f"the containerPort, Service port and NetworkPolicy port must all be {REDIS_PORT}; got "
        f"{redis_ports!r}. A policy on the wrong port applies cleanly and drops the traffic"
    )


def test_the_rendered_redis_pod_reads_only_its_own_secret():
    found = [
        pod_references(template)
        for _role, _tpl, doc in rendered_docs()
        if (obj := K8sObject.from_item(doc)).name == REDIS_SERVICE
        and (template := pod_template(obj)) is not None
    ]
    assert len(found) == 1, (
        f"expected one rendered {REDIS_SERVICE} workload; got {len(found)}"
    )
    assert redis_reads_only_its_own_secret(found[0]), (
        f"the {REDIS_SERVICE} pod names {sorted(found[0])}; every input it names moves its "
        f"checksum/restart, so a portal ConfigMap or Secret here stops sign-in on a "
        f"portal config change"
    )


# Co-location keeps the NetworkPolicy with Authelia: in another role, `--tags authelia` stages a
# portal with no path to its session store, and `build_k8s_dep_map` derives no edge from a sibling
# role.


def the_policy_ships_with_the_workload(deployment_role, policy_role):
    """True when one role renders both the redis Deployment and the policy admitting authelia.

    Roles are compared rather than filenames: the defect is the SPLIT, and it is a split
    whatever the two files are called.
    """
    return (
        deployment_role is not None
        and policy_role is not None
        and deployment_role == policy_role
    )


def test_a_co_located_policy_is_clean():
    assert the_policy_ships_with_the_workload("authelia", "authelia")


def test_a_policy_in_a_sibling_role_is_flagged():
    """The split state: the Deployment in authelia, the policy in netpol-baseline."""
    assert not the_policy_ships_with_the_workload("authelia", "netpol-baseline")


def test_a_missing_policy_is_flagged():
    """Retiring the policy without retiring redis is the same outage by a different route."""
    assert not the_policy_ships_with_the_workload("authelia", None)


@pytest.fixture(scope="module")
def redis_doc_roles():
    """Which role renders the redis Deployment, and which renders the policy selecting it."""
    roles: dict[str, str] = {}
    for role, _tpl, doc in rendered_docs():
        meta = doc.get("metadata") or {}
        if doc.get("kind") == "Deployment" and meta.get("name") == REDIS_SERVICE:
            roles["deployment"] = role
        elif doc.get("kind") == "NetworkPolicy":
            selector = ((doc.get("spec") or {}).get("podSelector") or {}).get(
                "matchLabels"
            ) or {}
            if selector.get("app") == REDIS_SERVICE:
                roles["policy"] = role
    assert "deployment" in roles, (
        f"the render produced no {REDIS_SERVICE} Deployment, so the comparison below would "
        f"pass over nothing"
    )
    return roles


def test_the_redis_policy_ships_in_the_role_that_deploys_redis(redis_doc_roles):
    assert the_policy_ships_with_the_workload(
        redis_doc_roles["deployment"], redis_doc_roles.get("policy")
    ), (
        f"the NetworkPolicy admitting authelia to {REDIS_SERVICE} must be rendered by the same "
        f"role as the {REDIS_SERVICE} Deployment; got deployment in "
        f"{redis_doc_roles['deployment']!r} and policy in {redis_doc_roles.get('policy')!r}. "
        f"Split across roles, `--tags authelia` deploys a portal that cannot start (#1609)"
    )


WAIT_INIT = "wait-for-redis"


def the_portal_waits_for_its_session_store(pod_spec):
    """True when an init container gates on the redis Service before the portal starts.

    Authelia retries the session backend 19 times at 500ms and then EXITS, about 9.5s of
    tolerance (`internal/session/provider.go`, `StartupCheck` at v4.39.21). A new redis pod
    outruns it while `networkpolicy-authelia-redis` is not yet programmed for that pod: redis is
    1/1, the log names an `i/o timeout`, and the packets are dropped. That recurs on any
    recreation of the redis pod, so the wait is not first-deploy-only scaffolding.

    Reads the container's own command for the Service name and the port, never its comment.
    """
    for container in pod_spec.get("initContainers") or []:
        if container["name"] != WAIT_INIT:
            continue
        script = container["command"][-1]
        return REDIS_SERVICE in script and str(REDIS_PORT) in script
    return False


GOOD_POD_SPEC: dict[str, object] = {
    "initContainers": [
        {
            "name": WAIT_INIT,
            "command": [
                "/bin/sh",
                "-c",
                f"until redis-cli -h {REDIS_SERVICE} -p {REDIS_PORT} ping | grep -q PONG; "
                "do sleep 2; done",
            ],
        }
    ],
    "containers": [{"name": "authelia"}],
}


def test_a_pod_that_waits_for_redis_is_clean():
    assert the_portal_waits_for_its_session_store(GOOD_POD_SPEC)


def test_a_pod_with_no_wait_is_flagged():
    assert not the_portal_waits_for_its_session_store(
        {"containers": GOOD_POD_SPEC["containers"]}
    )


def test_a_wait_on_some_other_service_is_flagged():
    """A gate naming the wrong host applies, passes instantly and proves nothing."""
    bad = {
        "initContainers": [
            {
                "name": WAIT_INIT,
                "command": [
                    "/bin/sh",
                    "-c",
                    "until nc -z somewhere-else 6379; do :; done",
                ],
            }
        ],
        "containers": GOOD_POD_SPEC["containers"],
    }
    assert not the_portal_waits_for_its_session_store(bad)


@pytest.fixture(scope="module")
def authelia_pod_spec():
    """The rendered authelia Deployment's pod spec."""
    for _role, _tpl, doc in rendered_docs():
        if doc.get("kind") != "Deployment":
            continue
        if (doc.get("metadata") or {}).get("name") != "authelia":
            continue
        return doc["spec"]["template"]["spec"]
    pytest.fail(
        "no rendered authelia Deployment, so the rules below would assert over nothing"
    )


def test_the_rendered_portal_waits_for_redis(authelia_pod_spec):
    assert the_portal_waits_for_its_session_store(authelia_pod_spec), (
        f"the authelia pod must gate on {REDIS_SERVICE}:{REDIS_PORT} in an init container. "
        f"Without it a policy-programming lag outruns Authelia's 9.5s retry budget and the "
        f"portal crashloops behind every forwardAuth route in the fleet (#1626). Got "
        f"{[c['name'] for c in authelia_pod_spec.get('initContainers') or []]!r}"
    )


def test_the_wait_gates_on_pong_rather_than_the_exit_code(authelia_pod_spec):
    """`redis-cli` exits 0 on a NOAUTH reply, so the exit code is not the signal.

    The password reaches it through `REDISCLI_AUTH` rather than argv, the same way the redis
    container's own probes read it.
    """
    wait = next(
        c for c in authelia_pod_spec["initContainers"] if c["name"] == WAIT_INIT
    )
    assert "PONG" in wait["command"][-1], (
        "the gate must read PONG out of redis-cli's output; its exit code is 0 on a NOAUTH "
        "reply, so an exit-code gate passes while redis rejects the connection"
    )
    env = {e["name"]: e for e in wait.get("env") or []}
    assert "REDISCLI_AUTH" in env, (
        f"redis-cli needs the password from the environment, not argv; got {sorted(env)!r}"
    )


def test_the_wait_runs_last_among_the_init_containers(authelia_pod_spec):
    """CrowdSec's seeding steps write a local emptyDir and need no network.

    Running them first overlaps their work with the policy lag this gate waits out, and leaves
    their documented hub -> config -> data ordering untouched.
    """
    names = [c["name"] for c in authelia_pod_spec["initContainers"]]
    assert names[-1] == WAIT_INIT, (
        f"{WAIT_INIT} must run last; got {names!r}. Ahead of CrowdSec's seeding it would hold "
        f"the network wait and the local copies in the wrong order"
    )


@pytest.fixture(scope="module")
def redis_pod():
    """The rendered redis pod spec and the redis.conf it mounts."""
    pod, conf = None, None
    for role, _tpl, doc in rendered_docs():
        name = (doc.get("metadata") or {}).get("name")
        if role != "authelia" or name != REDIS_SERVICE:
            continue
        if doc.get("kind") == "Deployment":
            pod = doc["spec"]["template"]["spec"]
        elif doc.get("kind") == "Secret":
            conf = doc["stringData"]["redis.conf"]
    assert pod and conf, f"no rendered {REDIS_SERVICE} Deployment and Secret"
    return pod, conf


def test_the_store_writes_its_data_to_a_claim_its_group_owns(redis_pod):
    pod, _conf = redis_pod
    volume = next(v for v in pod["volumes"] if v["name"] == "redis-data")
    assert volume["persistentVolumeClaim"]["claimName"] == "authelia-redis-data"
    group = pod["containers"][0]["securityContext"]["runAsGroup"]
    assert pod["securityContext"]["fsGroup"] == group


def test_the_store_saves_and_never_refuses_a_write_over_a_failed_save(redis_pod):
    pod, conf = redis_pod
    mounts = pod["containers"][0]["volumeMounts"]
    data = next(m["mountPath"] for m in mounts if m["name"] == "redis-data")
    assert {
        f"dir {data}",
        "save 60 1",
        "stop-writes-on-bgsave-error no",
        "shutdown-on-sigterm force",
    } <= set(conf.splitlines())


def run_dump_check(pod, tmp_path, checker_exit):
    """Run the rendered init script on `tmp_path`, with a stub checker that exits `checker_exit`.

    A `checker_exit` of None leaves the checker out of PATH.
    """
    script = pod["initContainers"][0]["command"][-1].replace("/data", str(tmp_path))
    stubs = {}
    if checker_exit is not None:
        stubs["redis-check-rdb"] = f"echo a-key-name\nexit {checker_exit}\n"
    bin_dir = fake_bin(tmp_path / "bin", **stubs)
    (bin_dir / "mv").symlink_to("/bin/mv")
    (tmp_path / "dump.rdb").write_text("dump")
    # Only the stubs on PATH, so a checker installed on this machine is not found.
    return run(["/bin/sh", "-c", script], env={"PATH": str(bin_dir)}, check=True)


def test_a_damaged_dump_is_set_aside_and_its_keys_stay_out_of_the_log(
    redis_pod, tmp_path
):
    proc = run_dump_check(redis_pod[0], tmp_path, checker_exit=1)
    assert not (tmp_path / "dump.rdb").exists()
    assert (tmp_path / "dump.rdb.damaged").exists()
    assert "a-key-name" not in proc.stdout + proc.stderr


@pytest.mark.parametrize("checker_exit", [0, None], ids=["sound", "no-checker"])
def test_a_dump_without_a_damaged_verdict_is_kept(redis_pod, tmp_path, checker_exit):
    run_dump_check(redis_pod[0], tmp_path, checker_exit)
    assert (tmp_path / "dump.rdb").exists()
