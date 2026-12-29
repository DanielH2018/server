"""observability's verify Job: Prometheus loaded its config.

`k8s/roles/observability/builder.py:verify` builds the Job, and the renderer emits it into
`observability-verify` (target slice D5).

Prometheus reloads `prometheus.yml` in place, so no rollout shows that a config edit took
effect. A refused config leaves the pod Ready on the old one. The rendered config carries
`PROMETHEUS_CONFIG_MARKER`, a digest of itself, and the Job reads the running config until it
holds that marker and the last reload succeeded. A reload success alone proves nothing: it may
be the old config's. A failure alone proves nothing either: it may be left from the config this
one replaces. So the Job waits out kubelet's ConfigMap sync and the reload interval, and fails
only at the end of `RELOAD_WAIT_SECONDS`. It dials the Prometheus Service, which the
observability baseline admits its own namespace to.

Inputs come from the Job's environment: `PROMETHEUS_URL` and `PROMETHEUS_CONFIG_MARKER`. Exit 0
when the config is loaded, 1 otherwise.

Run: python3 observability_verify.py (in the Job; it takes no arguments but --help)
     uv run pytest k8s/roles/observability/tests/test_observability_verify.py
"""

import functools
import json
import sys
import time
from collections.abc import Callable, Mapping

from flux_job_connect import open_url
from flux_job_verify import TIMEOUT, Failed, main

# Kubelet syncs a mounted ConfigMap about once a minute and --config.auto-reload looks every
# 30s, so a new config is loaded within about 3 minutes of the apply.
RELOAD_WAIT_SECONDS = 300
RELOAD_POLL_SECONDS = 10


def running_config(url: str) -> tuple[str, bool]:
    """The YAML the Prometheus at `url` runs, and whether its last reload succeeded.

    Raises:
        Exception: It did not answer with both: a refused connect, an error status or a
            body with neither field.
    """

    def field(path: str, name: str) -> object:
        with open_url(f"{url}{path}", timeout=TIMEOUT, retry_seconds=0) as response:
            return json.load(response)["data"][name]

    config = field("/api/v1/status/config", "yaml")
    succeeded = field("/api/v1/status/runtimeinfo", "reloadConfigSuccess")
    return str(config), succeeded is True


def await_config(
    read: Callable[[], tuple[str, bool]],
    marker: str,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Wait until `read()` returns a config holding `marker` whose reload succeeded.

    Two reads in a row must pass. Prometheus shows the new config before it has applied the
    scrape and rule parts of it, and records the reload's result after them.

    Raises:
        Failed: No two reads in a row passed within `RELOAD_WAIT_SECONDS`.
    """
    deadline = clock() + RELOAD_WAIT_SECONDS
    passes = 0
    while True:
        try:
            config, succeeded = read()
        except Exception as err:
            passes, state = 0, f"Prometheus did not answer ({err})"
        else:
            loaded = marker in config
            passes = passes + 1 if loaded and succeeded else 0
            state = (
                f"the running config {'holds' if loaded else 'does not hold'} the marker and "
                f"the last reload {'succeeded' if succeeded else 'failed'}"
            )
        if passes == 2:
            return f"loaded: Prometheus runs the config marked {marker}"
        if passes == 0 and clock() >= deadline:
            raise Failed(
                f"Prometheus did not load the config marked {marker} within "
                f"{RELOAD_WAIT_SECONDS}s: {state}. "
                "`kubectl -n observability logs deploy/prometheus` names what it refused."
            )
        sleep(RELOAD_POLL_SECONDS)


def run(
    env: Mapping[str, str],
    prometheus: Callable[[], tuple[str, bool]],
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Wait until `prometheus` reports the config marked by the Job's environment.

    Raises:
        Failed: It did not within `RELOAD_WAIT_SECONDS`.
    """
    return [await_config(prometheus, env["PROMETHEUS_CONFIG_MARKER"], sleep=sleep)]


def _run_in_pod(env: Mapping[str, str]) -> list[str]:
    return run(env, functools.partial(running_config, env["PROMETHEUS_URL"]))


if __name__ == "__main__":
    sys.exit(main("observability-verify", __doc__, _run_in_pod))
