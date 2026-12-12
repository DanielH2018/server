"""prowlarr's verify Job: prove the `flaresolverr` NetworkPolicy refuses a pod that is not prowlarr.

`k8s/roles/prowlarr/builder.py:verify` builds the Job, and the renderer emits it into `prowlarr-verify` (target
slice D5, *A verify conversion lands as inert code*). It replaced the `flaresolverr-netpol-probe`
Job that `tasks/main.yml` applied until prowlarr's flip (#5594), and keeps that probe's two legs:

- the control: `prowlarr:<port>` must answer, so a pod with no network cannot pass;
- `flaresolverr:<port>` must refuse, or the headless browser that renders hostile pages is
  reachable from the whole namespace.

`flux_job_verify` runs both legs and decides what passes each. The pod's
`app: prowlarr-verify` label is a peer of prowlarr's fence, which the control needs, and not of
flaresolverr's, which admits `app: prowlarr` alone. prowlarr answers an unauthenticated request
with an error status or a redirect, which still passes the control. A refusal proves the policy
only if flaresolverr is up, and `prowlarr-verify` starts only once the `prowlarr` Kustomization
reads Ready, which waits on both Deployments' rollouts.

Inputs come from the Job's environment: `CONTROL_URL` and `FLARESOLVERR_URL`.
`PROWLARR_RENDER_DIGEST8` is in the spec only to rename the Job, and the script prints it.
Exit 0 when both legs pass, 1 when one fails, naming it.

Run: python3 prowlarr_verify.py (in the Job; it takes no arguments but --help)
     uv run pytest k8s/roles/prowlarr/tests/test_prowlarr_verify.py
"""

import sys
from collections.abc import Mapping

from flux_job_verify import CONTROL_RETRY_SECONDS, control, isolated, main


def run(
    env: Mapping[str, str], control_retry_seconds: float = CONTROL_RETRY_SECONDS
) -> list[str]:
    """Run the control, then the isolation leg, and return one report line each.

    Args:
        env: The Job's environment.
        control_retry_seconds: How long the control retries a refused connect.

    Raises:
        flux_job_verify.Failed: The first leg that failed.
    """
    return [
        f"verifying prowlarr's render {env.get('PROWLARR_RENDER_DIGEST8', 'unknown')}",
        control(
            env["CONTROL_URL"],
            "Check DNS, the Service, and that prowlarr's netpol_from still lists "
            "prowlarr-verify.",
            control_retry_seconds,
        ),
        isolated(
            env["FLARESOLVERR_URL"],
            accepted="flaresolverr accepted the connection from a pod that is not "
            "prowlarr, so NetworkPolicy flaresolverr is not taking effect",
            answered="a pod that is not prowlarr. The headless browser that renders "
            "hostile pages is exposed to the whole namespace.",
        ),
    ]


if __name__ == "__main__":
    sys.exit(main("prowlarr-verify", __doc__, run))
