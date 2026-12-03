"""Where `promote` keeps its state on the forge, and how a read of it parses.

`promote` keeps its state outside the cluster: the repository variables DEPLOY_HOLD and
PROD_DIGEST in GitHub, and the `prod` and `last-good` tags of the manifests artifact in GHCR.
Three readers read it: `forge.py`, for `promote.py` and the landing's pin gate; `probe.py
landing` (`diagnostics/probe_lib/promote_state.py`); and monitor-bridge's deploy-pipeline
exporter (`k8s/roles/monitor-bridge/files/deploy_pipeline.py`). This module owns the names all
three read by, the URLs of the REST and registry reads, and the parse of what comes back:
`variable_value` for a `gh variable get`, `parse_variables` for the REST listing, `commit_of`
for a manifest, and `parse_hold` for what a DEPLOY_HOLD value means.

Each reader keeps its own transport. The exporter's GETs carry an ETag cache that `forge.py`'s
do not, and every request `promote.py` makes goes through `forge.py`
(`scripts/deploy_tools/tests/promote/test_promote_forge_boundary.py`), so nothing here opens a
connection.

It imports nothing outside the standard library. monitor-bridge's pod ships it at
`/app/deploy_tools/forge_state.py`, beside no other first-party module
(`k8s/roles/monitor-bridge/defaults/main.yml:monitor_bridge_script_modules`), so the pod imports
it by the same dotted name a checkout does.
"""

import re
from dataclasses import dataclass
from datetime import datetime

REPOSITORY = "DanielH2018/server"
# The repository variable that holds promotion: `none`, or why it is held (contract C2).
HOLD_VARIABLE = "DEPLOY_HOLD"
# The repository variable that records the digest `promote` last moved `prod` to.
DIGEST_VARIABLE = "PROD_DIGEST"
# What DEPLOY_HOLD reads while nothing holds promotion, and PROD_DIGEST before `prod` first moves.
NO_HOLD = "none"

REGISTRY = "ghcr.io"
ARTIFACT = "danielh2018/homelab-manifests"
# Includes the index and Docker types so a HEAD returns the tag's digest rather than a 404.
MANIFEST_ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)
# `flux push artifact --revision master@sha1:<sha>` writes the commit under this annotation, and
# source-controller copies it into an OCIRepository's `status.artifact.metadata`.
REVISION_ANNOTATION = "org.opencontainers.image.revision"
_REVISION = re.compile(r"master@sha1:([0-9a-f]{40})")

API = "https://api.github.com/repos/" + REPOSITORY
VARIABLES_URL = API + "/actions/variables"


def token_url(repository: str = ARTIFACT) -> str:
    """The GHCR endpoint that issues a pull token for `repository`."""
    return f"https://{REGISTRY}/token?scope=repository:{repository}:pull&service={REGISTRY}"


def manifest_url(reference: str, repository: str = ARTIFACT) -> str:
    """The GHCR URL of the manifest `reference`, a tag or a digest, names in `repository`."""
    return f"https://{REGISTRY}/v2/{repository}/manifests/{reference}"


def commit_of(annotations: object) -> str:
    """The commit a manifest's annotations name under `REVISION_ANNOTATION`.

    Args:
        annotations: a manifest's `annotations`, or an OCIRepository's
            `status.artifact.metadata`, as parsed from JSON.

    Raises:
        ValueError: `annotations` is not a mapping, or carries no revision of the form
            `master@sha1:<40 hex>`.
    """
    revision = (
        annotations.get(REVISION_ANNOTATION) if isinstance(annotations, dict) else None
    )
    match = _REVISION.fullmatch(revision) if isinstance(revision, str) else None
    if match is None:
        raise ValueError(
            f"no {REVISION_ANNOTATION} of the form master@sha1:<sha>, got {revision!r}"
        )
    return match.group(1)


@dataclass(frozen=True)
class Variable:
    """One repository variable as the REST listing returns it.

    Attributes:
        value: the value, stripped of surrounding whitespace.
        updated_at: when it was last written, in seconds since the epoch.
    """

    value: str
    updated_at: float


def parse_variables(body: object) -> dict[str, Variable]:
    """The variables in a `GET VARIABLES_URL` body, by name.

    Raises:
        ValueError: the body is not a listing of named variables with a value and a time.
    """
    listing = body.get("variables") if isinstance(body, dict) else None
    if not isinstance(listing, list):
        raise ValueError(f"the variables listing is not a list: {body!r:.200}")
    found = {}
    for entry in listing:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise ValueError(f"a variable has no name: {entry!r:.200}")
        if "updated_at" not in entry:
            raise ValueError(f"the variable {entry['name']} has no updated_at")
        found[entry["name"]] = Variable(
            str(entry.get("value", "")).strip(),
            datetime.fromisoformat(str(entry["updated_at"])).timestamp(),
        )
    return found


class VariableReadError(RuntimeError):
    """`gh variable get` failed for a reason other than an absent variable."""


def variable_value(name: str, returncode: int, stdout: str, stderr: str) -> str | None:
    """The value `gh variable get <name>` printed, or None when the variable does not exist.

    Args:
        name: the variable the command asked for.
        returncode: the command's exit code.
        stdout: what it printed, the value and a newline on success.
        stderr: what it printed on failure.

    Returns:
        The value stripped of surrounding whitespace, as `parse_variables` strips it.

    Raises:
        VariableReadError: the command failed for any other reason. The message carries its
            stderr, so a caller can tell a rate limit from a refusal.
    """
    if returncode == 0:
        return stdout.strip()
    # cli/cli pkg/cmd/variable/get maps the API's 404 to this message.
    if f"variable {name} was not found" in stderr:
        return None
    raise VariableReadError(
        f"gh variable get {name} exited {returncode}: {stderr.strip()}"
    )


@dataclass(frozen=True)
class Hold:
    """A DEPLOY_HOLD value, and what it means for a promotion.

    `promote.py decide` promotes only while DEPLOY_HOLD reads `none`. An absent or empty
    variable stops it as an error, and any other value holds it, the value naming why.

    Attributes:
        value: the value stripped of surrounding whitespace, or None when the variable does
            not exist.
    """

    value: str | None

    @property
    def clear(self) -> bool:
        """Whether promotion may proceed: the value reads `none`."""
        return self.value == NO_HOLD

    @property
    def reason(self) -> str | None:
        """The hold's reason, or None when the value is `none`, empty or absent."""
        return None if self.clear or not self.value else self.value


def parse_hold(value: str | None) -> Hold:
    """`value`, as read from DEPLOY_HOLD by any reader, as a `Hold`."""
    return Hold(None if value is None else value.strip())
