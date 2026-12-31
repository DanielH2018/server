"""The forge adapter: every GitHub and GHCR call that `promote.py` makes.

`promote.py` decides which published master commit the cluster's `prod` tag moves to. Every
fact it reads from outside the checkout comes through this module:

- `Registry`, in `forge_registry.py` and re-exported here, speaks the OCI distribution API to ghcr.io: the token request, the manifest
  fetch and the manifest `HEAD`, and a bundle's files read out of its layer, for `decide`'s
  pulls and `land-wait`. It lists no tags, so a run's request count does not grow with the
  number of published versions.
- `GitHub` reads a repository variable through `gh variable get`, and a commit's check-runs,
  commit statuses and pull requests through the REST API, and refuses a REST call it has no
  token for: the anonymous quota is 60 an hour per source IP. It writes one variable, DEPLOY_HOLD,
  through `gh variable set`, for `decide`'s forward-only gate hold. For `promote.py prune` it also lists the
  artifact's package versions and deletes one, through the Packages API.
- `Cosign` runs `cosign verify` under the identity the cluster's OCIRepository checks.
- `Discord` posts `promote.py hold`'s messages to the deploy Discord channel, through the webhook
  in the `DEPLOY_DISCORD_WEBHOOK` repository secret. It never prints the URL.

Each read returns a value, returns None for "absent", or raises `ForgeError`. What absent and
error MEAN for a promotion is `promote.py`'s business, not this module's. A forge move
rewrites this module and leaves `promote.py` alone.

Every HTTP request goes through a `Transport`, a callable taking the method, the URL and the
headers: `LIVE_TRANSPORT`, or the tests' fake, which models a registry and counts requests.

`scripts/deploy_tools/tests/promote/test_promote_forge_boundary.py` holds the boundary.
"""

import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime


from lib import gh_rate_limit
from lib.json_types import JsonValue, as_object_list

# The parsed check-run every CI grader reads. `ci_verdict` imports nothing first-party.
from lib import host_modules
from ci_verdict import CheckRun, CommitStatus, WorkflowRun, parse_check_runs
from github_rest import GITHUB_API, count_github_call, github_token
from deploy_tools.forge_transport import (
    TIMEOUT_S,
    ForgeError,
    Response as Response,
    Transport,
    _api_message,
    _json,
    retrying,
    urllib_post as urllib_post,
    urllib_transport,
)
from deploy_tools.forge_transport import DISCORD_MAX as DISCORD_MAX, Discord as Discord
from deploy_tools.forge_registry import (
    Registry as Registry,
    require_first_run as require_first_run,
)
from deploy_tools import forge_state
from deploy_tools.forge_state import ARTIFACT, REGISTRY, REPOSITORY


# A container package owned by the user account, not the repository, so the path starts at /users.
PACKAGE_VERSIONS_URL = "https://api.github.com/users/DanielH2018/packages/container/homelab-manifests/versions"
# A listing longer than VERSION_PAGES_MAX pages is an error, not a truncation: `prune` reads a
# digest missing from the listing as deleted.
VERSIONS_PER_PAGE = 100
VERSION_PAGES_MAX = 300
# A commit's statuses, 100 to a page: one page hid 13 of 113 and hung verify.
STATUS_PAGE_SIZE, STATUS_PAGES_MAX = 100, 20
# The login that posts each status `promote` reads. A key that ends in `/` covers every context
# under it. `promote.yml`'s `reconcile` checks out nothing, so it names its login itself.
STATUS_AUTHORS = {
    "flux/": "danielh2018-flux-status[bot]",
    "homelab/upgrade-gates": "DanielH2018",
    "homelab/promote-verdict": "github-actions[bot]",
}
# A commit's check-runs, 100 to a page, the same shape as its statuses.
CHECK_RUN_PAGE_SIZE, CHECK_RUN_PAGES_MAX = 100, 20
# GitHub asks for at least one second between mutating requests; a burst trips a secondary-limit 403
# that reads like a permission error.
DELETE_PAUSE_S = 1.0
# A retry of a delete that did land answers 404, which reads as already gone.
DELETE_TRIES = 3
DELETE_RETRY_PAUSE_S = 10.0

# The keyless identity the `promote` workflow signs under, which the OCIRepository `homelab` checks.
SIGNER_IDENTITY = "https://github.com/DanielH2018/server/.github/workflows/promote.yml@refs/heads/master"
SIGNER_ISSUER = "https://token.actions.githubusercontent.com"

# cosign verify fetches the signature, then reaches Sigstore's transparency log.
COSIGN_TIMEOUT_S = 120


def status_author(context: str) -> str | None:
    """The login that posts `context`, or None for a context `STATUS_AUTHORS` does not name."""
    family = context.partition("/")[0] + "/"
    return STATUS_AUTHORS.get(context) or STATUS_AUTHORS.get(family)


class GitHub:
    """One GitHub repository: a variable through `gh`, check-runs and packages through REST."""

    def __init__(
        self,
        transport: Transport,
        token: Callable[[], str | None],
        run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        repository: str = REPOSITORY,
        versions_per_page: int = VERSIONS_PER_PAGE,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Holds the two ways in.

        Args:
            transport: sends each REST request.
            token: looks up the bearer token for REST calls, or returns None when there is
                none. It is asked again before each REST call until it answers, so one
                failed lookup fails only that call; the call raises `ForgeError` before
                it is sent. The variable read does not use it, because `gh` reads
                `GH_TOKEN` from its own environment.
            run: starts the `gh` subprocess.
            repository: the `owner/name` slug.
            versions_per_page: the page size of the package listing.
            sleep: waits DELETE_PAUSE_S before each delete, and DELETE_RETRY_PAUSE_S
                before each retry of one.
        """
        self._transport = transport
        self._lookup_token = token
        self._token: str | None = None
        self._run = run
        self.repository = repository
        self._versions_per_page = versions_per_page
        self._sleep = sleep

    def variable(self, name: str) -> str | None:
        """The value of repository variable `name`, or None when the variable does not exist.

        The value comes back stripped of surrounding whitespace (`forge_state.variable_value`).

        Raises:
            ForgeError: `gh` failed for any other reason, or did not finish.
        """
        argv = ["gh", "variable", "get", name, "-R", self.repository]
        try:
            proc = gh_rate_limit.retried(
                lambda: self._run(
                    argv, capture_output=True, text=True, timeout=TIMEOUT_S
                ),
                self._sleep,
                run=self._run,
            )
        except (OSError, subprocess.TimeoutExpired) as err:
            raise ForgeError(f"gh variable get {name}: {err}") from err
        try:
            return forge_state.variable_value(
                name, proc.returncode, proc.stdout, proc.stderr
            )
        except forge_state.VariableReadError as err:
            raise ForgeError(str(err)) from err

    def check_runs(self, sha: str) -> list[CheckRun]:
        """Every check-run GitHub holds for commit `sha`, page after page.

        One page holds 100 runs, and a commit can carry more, so a single read would hide a
        failing or pending run on page 2. The endpoint reports `total_count`, so a read
        that collects fewer runs than that is refused rather than returned as complete. A
        re-run can appear twice across pages; the caller reduces runs by name.

        Raises:
            ForgeError: any status but 200 on any page, a body without a `check_runs` list or
                an integer `total_count`, fewer runs than `total_count`, more than
                CHECK_RUN_PAGES_MAX pages, an entry that is not an object, or no answer.
        """
        runs: list[JsonValue] = []
        for page in range(1, CHECK_RUN_PAGES_MAX + 1):
            url = (
                f"https://api.github.com/repos/{self.repository}/commits/{sha}/check-runs"
                f"?per_page={CHECK_RUN_PAGE_SIZE}&page={page}"
            )
            response = self._rest("GET", url)
            if response.status != 200:
                raise ForgeError(
                    f"check-runs for {sha}: HTTP {response.status}"
                    f"{_api_message(response)} (page {page})"
                )
            body = _json(response, f"check-runs for {sha}")
            found = body.get("check_runs") if isinstance(body, dict) else None
            total = body.get("total_count") if isinstance(body, dict) else None
            if not isinstance(found, list):
                raise ForgeError(
                    f"check-runs for {sha}: the body has no check_runs list"
                )
            if not isinstance(total, int) or isinstance(total, bool):
                raise ForgeError(f"check-runs for {sha}: the body has no total_count")
            runs.extend(found)
            if len(found) < CHECK_RUN_PAGE_SIZE or len(runs) >= total:
                # A run created between page reads can push the count past total_count; only a
                # shortfall means a page went missing.
                if len(runs) < total:
                    raise ForgeError(
                        f"check-runs for {sha}: read {len(runs)} of {total} runs"
                    )
                try:
                    return parse_check_runs(runs)
                except ValueError as exc:
                    raise ForgeError(f"check-runs for {sha}: {exc}") from exc
        raise ForgeError(f"check-runs for {sha}: more than {CHECK_RUN_PAGES_MAX} pages")

    def runs(self, workflow: str, status: str) -> list[WorkflowRun]:
        """The newest 100 runs of `workflow`, a file name such as `promote.yml`, with `status`.

        Raises:
            ForgeError: any status but 200, a body without a `workflow_runs` list, a run
                that is not an object, or no answer.
        """
        url = (
            f"https://api.github.com/repos/{self.repository}/actions/workflows/{workflow}"
            f"/runs?status={status}&per_page=100"
        )
        response = self._rest("GET", url)
        if response.status != 200:
            raise ForgeError(f"{workflow} runs: HTTP {response.status}")
        runs = _json(response, f"{workflow} runs")
        runs = runs.get("workflow_runs") if isinstance(runs, dict) else None
        if not isinstance(runs, list):
            raise ForgeError(f"{workflow} runs: the body has no workflow_runs list")
        try:
            return [WorkflowRun.parse(run) for run in runs]
        except ValueError as exc:
            raise ForgeError(f"{workflow} runs: {exc}") from exc

    def run_jobs(self, run_id: object) -> list[dict]:
        """The jobs of one workflow run, the newest attempt's, 100 to a page.

        One page holds every job of a promote run.

        Raises:
            ForgeError: any status but 200, a body without a `jobs` list, a job that is not an
                object, or no answer.
        """
        url = (
            f"https://api.github.com/repos/{self.repository}/actions/runs/{run_id}/jobs"
            "?per_page=100"
        )
        response = self._rest("GET", url)
        if response.status != 200:
            raise ForgeError(f"run {run_id} jobs: HTTP {response.status}")
        jobs = _json(response, f"run {run_id} jobs")
        jobs = jobs.get("jobs") if isinstance(jobs, dict) else None
        if not isinstance(jobs, list):
            raise ForgeError(f"run {run_id} jobs: the body has no jobs list")
        try:
            return as_object_list(jobs, "jobs")
        except ValueError as exc:
            raise ForgeError(f"run {run_id} jobs: {exc}") from exc

    def statuses(self, sha: str, since: datetime | None = None) -> dict[str, str]:
        """The newest commit status per context on commit `sha`, as `{context: state}`.

        Reads GitHub's statuses listing and keeps the newest status of each context, page
        after page: one page holds 100 statuses, and a commit can carry more. A
        state is `pending`, `success`, `failure` or `error`. A context with no status from
        its `STATUS_AUTHORS` login is absent from the map, which the caller must never read
        as success. With `since`, a status whose `updated_at` precedes it, or is unreadable,
        is absent too.

        Raises:
            ForgeError: any status but 200 on any page, a body that is not a list,
                more than STATUS_PAGES_MAX pages, or no answer.
        """
        return {
            status.context: status.state
            for status in self._newest_statuses(sha)
            if status.state and (since is None or status.updated_at >= since)
        }

    def status(self, sha: str, context: str) -> tuple[str, datetime] | None:
        """The newest status of `context` on commit `sha`, as `(state, updated_at)`.

        Returns:
            None when the commit carries no status of that context from its
            `STATUS_AUTHORS` login. An `updated_at` that is missing or malformed reads as
            the earliest time, so an age bound refuses it.

        Raises:
            ForgeError: as `statuses` does, or `STATUS_AUTHORS` does not name `context`.
        """
        if status_author(context) is None:
            raise ForgeError(f"STATUS_AUTHORS names no author for the status {context}")
        for status in self._newest_statuses(sha):
            if status.context == context:
                return status.state, status.updated_at
        return None

    def _newest_statuses(self, sha: str) -> list[CommitStatus]:
        """The newest status of each context on `sha` that its `STATUS_AUTHORS` login posted.

        Reads every page up to the first short one. GitHub lists the newest status first, and
        two posts can carry the same second, so the first one listed wins.
        """
        seen: dict[str, CommitStatus] = {}
        for page in range(1, STATUS_PAGES_MAX + 1):
            url = (
                f"https://api.github.com/repos/{self.repository}/commits/{sha}/statuses"
                f"?per_page={STATUS_PAGE_SIZE}&page={page}"
            )
            response = self._rest("GET", url)
            if response.status != 200:
                raise ForgeError(
                    f"statuses for {sha}: HTTP {response.status}"
                    f"{_api_message(response)} (page {page})"
                )
            found = _json(response, f"statuses for {sha}")
            if not isinstance(found, list):
                raise ForgeError(f"statuses for {sha}: the body is not a list")
            for entry in found:
                if not isinstance(entry, dict):
                    continue
                status = CommitStatus.parse(entry)
                author = status_author(status.context)
                if author is not None and status.creator == author:
                    seen.setdefault(status.context, status)
            if len(found) < STATUS_PAGE_SIZE:
                return list(seen.values())
        raise ForgeError(f"statuses for {sha}: more than {STATUS_PAGES_MAX} pages")

    def commit_pulls(self, sha: str) -> list[dict]:
        """The pull requests GitHub associates with commit `sha`, up to a page of 100.

        Raises:
            ForgeError: any status but 200, a body that is not a JSON list of objects, or no
                answer.
        """
        url = (
            f"https://api.github.com/repos/{self.repository}/commits/{sha}/pulls"
            "?per_page=100"
        )
        response = self._rest("GET", url)
        if response.status != 200:
            raise ForgeError(
                f"pull requests for {sha}: HTTP {response.status}{_api_message(response)}"
            )
        body = _json(response, f"pull requests for {sha}")
        if not isinstance(body, list):
            raise ForgeError(f"pull requests for {sha}: the body is not a list")
        try:
            return as_object_list(body, "pulls")
        except ValueError as exc:
            raise ForgeError(f"pull requests for {sha}: {exc}") from exc

    def set_variable(self, name: str, value: str) -> None:
        """Set repository variable `name` to `value` through `gh`, which reads `GH_TOKEN`.

        Raises:
            ForgeError: `gh` failed, or did not finish.
        """
        argv = ["gh", "variable", "set", name, "--body", value, "-R", self.repository]
        try:
            proc = self._run(argv, capture_output=True, text=True, timeout=TIMEOUT_S)
        except (OSError, subprocess.TimeoutExpired) as err:
            raise ForgeError(f"gh variable set {name}: {err}") from err
        if proc.returncode != 0:
            raise ForgeError(
                f"gh variable set {name} exited {proc.returncode}: {proc.stderr.strip()}"
            )

    def package_versions(self) -> list[dict]:
        """Every version of the artifact's package, as the Packages API returns each one.

        Reads page after page until one comes back empty, so the list is the whole listing or
        an error, never a prefix of it.

        Raises:
            ForgeError: any status but 200 on any page, a page that is not a JSON list of
                objects, more than VERSION_PAGES_MAX pages, or no answer.
        """
        versions = []
        for page in range(1, VERSION_PAGES_MAX + 1):
            url = (
                f"{PACKAGE_VERSIONS_URL}?per_page={self._versions_per_page}&page={page}"
            )
            response = self._rest("GET", url)
            if response.status != 200:
                raise ForgeError(
                    f"package versions page {page}: HTTP {response.status}"
                    f"{_api_message(response)}"
                )
            body = _json(response, f"package versions page {page}")
            if not isinstance(body, list):
                raise ForgeError(
                    f"package versions page {page}: the body is not a list"
                )
            if not body:
                return versions
            try:
                versions.extend(as_object_list(body, "versions"))
            except ValueError as exc:
                raise ForgeError(f"package versions page {page}: {exc}") from exc
        raise ForgeError(
            f"package versions: more than {VERSION_PAGES_MAX} pages of "
            f"{self._versions_per_page}"
        )

    def delete_package_version(self, version_id: int) -> bool:
        """Delete one version of the artifact's package.

        Returns:
            True when the version was deleted, False when the API no longer holds it.

        Raises:
            ForgeError: any status but 204, 404 or 5xx, a 5xx on each of DELETE_TRIES
                tries, or no answer. A token without the package's Admin role gets a 403
                here.
        """
        url = f"{PACKAGE_VERSIONS_URL}/{version_id}"
        self._sleep(DELETE_PAUSE_S)
        tries_left = DELETE_TRIES - 1
        while True:
            response = self._rest("DELETE", url)
            if response.status == 204:
                return True
            if response.status == 404:
                return False
            if response.status < 500 or not tries_left:
                break
            self._sleep(DELETE_RETRY_PAUSE_S)
            tries_left -= 1
        raise ForgeError(
            f"delete package version {version_id}: HTTP {response.status}"
            f"{_api_message(response)}"
        )

    def _rest(self, method: str, url: str) -> Response:
        self._token = self._token or self._lookup_token()
        if not self._token:
            raise ForgeError(
                "no GitHub token, and a REST read never goes out anonymous: "
                "set GITHUB_TOKEN or GH_TOKEN, or run `gh auth login`"
            )
        count_github_call(method, url.removeprefix(f"{GITHUB_API}/"), self._token)
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": f"Bearer {self._token}",
        }
        return self._transport(method, url, headers)


class Cosign:
    """Runs `cosign verify` against the artifact's signer identity."""

    def __init__(
        self,
        run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        repository: str = ARTIFACT,
    ) -> None:
        self._run = run
        self.repository = repository

    def verify(self, digest: str) -> None:
        """Verify the signature on the artifact version `digest` names.

        Raises:
            ForgeError: cosign exited non-zero or did not finish. A missing signature, a
                wrong identity and an unreachable Sigstore all land here, so the caller
                cannot mistake an outage for an unsigned version.
        """
        argv = [
            "cosign",
            "verify",
            "--certificate-identity",
            SIGNER_IDENTITY,
            "--certificate-oidc-issuer",
            SIGNER_ISSUER,
            f"{REGISTRY}/{self.repository}@{digest}",
        ]
        try:
            proc = self._run(
                argv, capture_output=True, text=True, timeout=COSIGN_TIMEOUT_S
            )
        except (OSError, subprocess.TimeoutExpired) as err:
            raise ForgeError(f"cosign verify {digest}: {err}") from err
        if proc.returncode != 0:
            raise ForgeError(
                f"cosign verify {digest} exited {proc.returncode}: {proc.stderr.strip()}"
            )


@dataclass(frozen=True)
class Forge:
    """The three clients `promote.py` reads through.

    Attributes:
        registry: the GHCR client for the artifact's repository.
        github: the repository's variable and check-runs reader.
        cosign: the signature check.
    """

    registry: Registry
    github: GitHub
    cosign: Cosign


LIVE_TRANSPORT = retrying(urllib_transport)


def connect(
    env: Mapping[str, str],
    transport: Transport = LIVE_TRANSPORT,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> Forge:
    """The live clients, with `GITHUB_TOKEN` from `env` for the registry and REST calls.

    Without `GITHUB_TOKEN`, as on a host, the REST calls take `github_rest.github_token`'s
    answer (`GH_TOKEN`, then `gh auth token`), and the registry pulls anonymously: a `gh`
    login token usually lacks the `read:packages` scope GHCR's token endpoint checks.

    `gh` reads `GH_TOKEN` from the environment it inherits, which the workflow sets to
    `PROMOTE_TOKEN` on the step that runs `promote.py decide`. `GITHUB_TOKEN` wins for REST,
    so there the job token, not `PROMOTE_TOKEN`, reads the check-runs and statuses.
    """
    token = env.get("GITHUB_TOKEN") or None
    return Forge(
        registry=Registry(transport, token),
        github=GitHub(transport, lambda: token or github_token(env, run), run=run),
        cosign=Cosign(run=run),
    )
