"""Authelia's sessions live in redis, and the store keeps them across its own restart.

Without a `session.redis` block Authelia keeps sessions in memory, so every roll of the
Deployment signs everyone out behind a Ready pod and a green deploy.

- **The three ports agree at 6379.** The containerPort, the Service port and the NetworkPolicy's
  port are written apart, and a policy on the wrong port applies and drops the traffic.
- **`authelia-redis` restarts on its own Secret only.** Its pod names no other ConfigMap or
  Secret, so its `checksum/restart` never moves on a portal config change, which would stop
  sign-in several times a day.
- **The store persists.** The data volume is a claim the redis group can write, the config
  saves it, and a failed save refuses no write.
- **A damaged dump never blocks sign-in.** The init container renames a dump redis would exit
  on, and keeps every other one.
"""

import pytest
from _authelia_render import authelia_doc, config, pod_spec
from lib.k8s_objects import K8sObject
from lib.proc_testing import fake_bin, run
from renderer.renderer_lib.pod_names import pod_references, pod_template

REDIS_PORT = 6379
REDIS_SERVICE = "authelia-redis"


def sessions_are_stored_in_redis(session):
    """True when the session provider is redis and points at the in-cluster Service."""
    redis = session.get("redis") or {}
    return redis.get("host") == REDIS_SERVICE and redis.get("port") == REDIS_PORT


def redis_reads_only_its_own_secret(references):
    """True when the redis pod names the `authelia-redis` Secret and nothing else."""
    return set(references) == {("Secret", REDIS_SERVICE)}


def test_a_session_with_no_redis_block_is_flagged():
    """The state this setup exists to prevent: the provider silently falls back to memory."""
    assert not sessions_are_stored_in_redis({"secret": "x"})


def test_a_redis_pod_reading_the_portal_config_is_flagged():
    assert not redis_reads_only_its_own_secret(
        {("Secret", REDIS_SERVICE), ("Secret", "authelia-config")}
    )


def test_the_rendered_session_provider_is_redis():
    session = config()["session"]
    assert sessions_are_stored_in_redis(session), session.get("redis")


def test_the_rendered_redis_ports_agree():
    policy = authelia_doc("NetworkPolicy", REDIS_SERVICE)
    assert {
        "container": pod_spec(REDIS_SERVICE)["containers"][0]["ports"][0][
            "containerPort"
        ],
        "service": authelia_doc("Service", REDIS_SERVICE)["spec"]["ports"][0]["port"],
        "networkpolicy": policy["spec"]["ingress"][0]["ports"][0]["port"],
    } == dict.fromkeys(("container", "service", "networkpolicy"), REDIS_PORT)


def test_the_rendered_redis_pod_reads_only_its_own_secret():
    template = pod_template(
        K8sObject.from_item(authelia_doc("Deployment", REDIS_SERVICE))
    )
    assert template is not None
    references = pod_references(template)
    assert redis_reads_only_its_own_secret(references), sorted(references)


def test_the_redis_policy_ships_in_the_role_that_deploys_redis():
    """In another role, `--tags authelia` stages a portal with no path to its session store."""
    authelia_doc("Deployment", REDIS_SERVICE)
    policy = authelia_doc("NetworkPolicy", REDIS_SERVICE)
    assert policy["spec"]["podSelector"]["matchLabels"] == {"app": REDIS_SERVICE}


def test_the_wait_gates_on_pong_rather_than_the_exit_code():
    """The portal exits after 9.5s without redis, and a new redis pod's policy can lag longer.

    `redis-cli` exits 0 on a NOAUTH reply, so the exit code is not the signal. The password
    reaches it through `REDISCLI_AUTH` rather than argv. `-t` bounds one try, because a try
    with no limit outlives the outage by the kernel's connect timeout.
    """
    (wait,) = [c for c in pod_spec()["initContainers"] if c["name"] == "wait-for-redis"]
    script = wait["command"][-1]
    assert f"redis-cli -h {REDIS_SERVICE} -p {REDIS_PORT} -t 2 ping" in script
    assert "PONG" in script
    assert "REDISCLI_AUTH" in {e["name"] for e in wait["env"]}


def test_the_store_writes_its_data_to_a_claim_its_group_owns():
    pod = pod_spec(REDIS_SERVICE)
    volume = next(v for v in pod["volumes"] if v["name"] == "redis-data")
    assert volume["persistentVolumeClaim"]["claimName"] == "authelia-redis-data"
    group = pod["containers"][0]["securityContext"]["runAsGroup"]
    assert pod["securityContext"]["fsGroup"] == group


def test_the_store_saves_and_never_refuses_a_write_over_a_failed_save():
    mounts = pod_spec(REDIS_SERVICE)["containers"][0]["volumeMounts"]
    data = next(m["mountPath"] for m in mounts if m["name"] == "redis-data")
    conf = authelia_doc("Secret", REDIS_SERVICE)["stringData"]["redis.conf"]
    assert {
        f"dir {data}",
        "save 60 1",
        "stop-writes-on-bgsave-error no",
        "shutdown-on-sigterm force",
    } <= set(conf.splitlines())


def run_dump_check(tmp_path, checker_exit):
    """Run the rendered init script on `tmp_path`, with a stub checker that exits `checker_exit`.

    A `checker_exit` of None leaves the checker out of PATH.
    """
    init = pod_spec(REDIS_SERVICE)["initContainers"][0]
    script = init["command"][-1].replace("/data", str(tmp_path))
    stubs = {}
    if checker_exit is not None:
        stubs["redis-check-rdb"] = f"echo checker-output\nexit {checker_exit}\n"
    bin_dir = fake_bin(tmp_path / "bin", **stubs)
    (bin_dir / "mv").symlink_to("/bin/mv")
    (tmp_path / "dump.rdb").write_text("dump")
    # Only the stubs on PATH, so a checker installed on this machine is not found.
    return run(["/bin/sh", "-c", script], env={"PATH": str(bin_dir)}, check=True)


def test_a_damaged_dump_is_set_aside_and_the_checker_stays_quiet(tmp_path):
    proc = run_dump_check(tmp_path, checker_exit=1)
    assert not (tmp_path / "dump.rdb").exists()
    assert (tmp_path / "dump.rdb.damaged").exists()
    assert "checker-output" not in proc.stdout + proc.stderr


@pytest.mark.parametrize("checker_exit", [0, None], ids=["sound", "no-checker"])
def test_a_dump_without_a_damaged_verdict_is_kept(tmp_path, checker_exit):
    run_dump_check(tmp_path, checker_exit)
    assert (tmp_path / "dump.rdb").exists()
