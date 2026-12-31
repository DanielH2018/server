"""The CI contexts a promotion requires, read from the checkout, and `promote.py ci-verdict`.

`decide` reduces each candidate's check-runs with the shared `ci_verdict` (`hosts/lib/`) over
the contexts `read_ci_contexts` returns, so a promotion, `homelab-checkout-sync` and the host packages'
builder agree on what green means. `ci_check` waits for that verdict on one commit, for the last
step of promote's `contexts` job. `promote.py` re-exports all three names.
"""

import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

import yaml


from lib import yaml_fast
from lib.cli_help import error
from lib.exit_codes import FAILED, OK
from lib.progress import OnChange

from deploy_tools import forge
from deploy_tools.promote_lib.prune import READ_ERRORS, ReadError

# ci_verdict imports nothing first-party, so this pulls in no other host module.
from lib import host_modules
from ci_verdict import CIVerdict, ci_verdict

CI_CONTEXTS_SOURCE = "estate/vars.yml"
CI_CONTEXTS_KEY = "ci_required_contexts"
# A wait that ends before CI does leaves the commit unpromoted until the next merge, so it covers
# the longest whole run on master, 1406 s. It runs inside the `contexts` job of promote.yml.
CI_WAIT_S = 25 * 60
# A poll is one or two of the 1,000 GitHub reads an hour that every job of the repository shares.
CI_POLL_S = 10


def read_ci_contexts(path: Path) -> list[str]:
    """The `ci_required_contexts` list in the YAML file at `path`.

    Raises:
        ReadError: the file is unreadable, or the key is missing or is anything but a
            non-empty list of non-empty strings. A Jinja reference such as
            `"{{ ci_required_contexts }}"`, which the retired deployer's role default held, is a
            string, so it raises too.
    """
    try:
        data = yaml_fast.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as err:
        raise ReadError(f"{path}: {err}") from err
    value = data.get(CI_CONTEXTS_KEY) if isinstance(data, dict) else None
    listed = value if isinstance(value, list) else []
    names = [name for name in listed if isinstance(name, str) and name.strip()]
    if not names or len(names) != len(listed):
        raise ReadError(
            f"{CI_CONTEXTS_KEY} in {path} must be a non-empty list of non-empty strings, "
            f"not {value!r}"
        )
    return names


def ci_check(
    f: forge.Forge,
    repo: Path,
    sha: str,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Wait up to CI_WAIT_S for one commit's CI verdict, as `decide` reduces it, and print it.

    A read of the check-runs that fails is tried again until the wait ends.

    Returns:
        0 only for `pass`.
    """
    try:
        contexts = frozenset(read_ci_contexts(repo / CI_CONTEXTS_SOURCE))
    except ReadError as err:
        error(f"ci-verdict {sha}: {err}")
        return FAILED
    deadline = clock() + CI_WAIT_S
    progress = OnChange(partial(print, flush=True))
    while True:
        try:
            verdict = ci_verdict(f.github.check_runs(sha), contexts)
            line = f"sha={sha} ci={verdict}"
        except READ_ERRORS as err:
            verdict = CIVerdict.PENDING
            line = f"::warning::ci-verdict {sha}: {err}; reading it again"
        progress(line)
        if verdict is not CIVerdict.PENDING:
            return OK if verdict is CIVerdict.PASS else FAILED
        if clock() >= deadline:
            error(f"ci-verdict {sha}: no verdict after {CI_WAIT_S // 60} minutes")
            return FAILED
        sleep(CI_POLL_S)
