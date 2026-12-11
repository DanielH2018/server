"""n8n's verify Job: prove the `n8n-broker` NetworkPolicy refuses a pod it does not name.

`verify(ctx)` in the role's `builder.py` writes the Job, and the renderer emits it into
`n8n-verify`, which Flux applies after `n8n` (target slice D5). It replaced the `n8n-netpol-probe` Job that
`tasks/main.yml` applied until n8n's flip (#5546), and keeps that probe's three legs:

- the control: `traefik:80` must answer, so a pod with no network cannot pass;
- `n8n:<web port>` must refuse, or the pod skipped Authelia, CrowdSec and the rate-limit;
- `n8n:<broker port>` must refuse, or the pod could register a task runner.

`flux_job_verify` runs every leg and decides what passes each. The pod's `app: n8n-verify`
label is a peer of neither n8n port, so the last two legs pass only on a refusal. traefik's web
entrypoint answers with a redirect to https, which urllib follows, and that still passes the
control. A refusal proves the policy only if n8n is up, and `n8n-verify` starts only once the
`n8n` Kustomization reads Ready, which waits on the Deployment's rollout.

Inputs come from the Job's environment: `CONTROL_URL`, `N8N_WEB_URL` and `N8N_BROKER_URL`.
`N8N_RENDER_DIGEST8` is in the spec only to rename the Job, and the script prints it. Exit 0
when every leg passes, 1 when one fails, naming it.

Run: python3 n8n_verify.py (in the Job; it takes no arguments but --help)
     uv run pytest k8s/roles/n8n/tests/test_n8n_verify.py
"""

import sys
from collections.abc import Mapping

from flux_job_verify import CONTROL_RETRY_SECONDS, control, isolated, main


def fenced(url: str, fence: str) -> str:
    """Prove the n8n port at `url` refuses this pod.

    Args:
        url: The n8n port under test.
        fence: Which peers the policy admits on that port, for the failure message.

    Raises:
        flux_job_verify.Failed: n8n accepted the connection, or the connect failed for a
            reason that is no refusal.
    """
    return isolated(
        url,
        accepted=f"n8n accepted the connection from a pod that is not {fence}, so "
        "NetworkPolicy n8n-broker is not taking effect (#1926)",
        answered=f"a pod that is not {fence}. NetworkPolicy n8n-broker is not taking "
        "effect (#1926).",
    )


def run(
    env: Mapping[str, str], control_retry_seconds: float = CONTROL_RETRY_SECONDS
) -> list[str]:
    """Run the control, then both isolation legs, and return one report line each.

    Args:
        env: The Job's environment.
        control_retry_seconds: How long the control retries a refused connect.

    Raises:
        flux_job_verify.Failed: The first leg that failed.
    """
    return [
        f"verifying n8n's render {env.get('N8N_RENDER_DIGEST8', 'unknown')}",
        control(
            env["CONTROL_URL"], "Check DNS and the Service.", control_retry_seconds
        ),
        fenced(env["N8N_WEB_URL"], "traefik or monitor-bridge"),
        fenced(env["N8N_BROKER_URL"], "n8n-runners"),
    ]


if __name__ == "__main__":
    sys.exit(main("n8n-verify", __doc__, run))
