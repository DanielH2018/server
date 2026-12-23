"""The GHCR half of `forge.py`: the OCI distribution reads `promote.py` makes of ghcr.io.

`forge.py` re-exports `Registry`, so a caller names it as `forge.Registry` and never imports
this module. The registry's names and URLs are `forge_state.py`'s.
"""

import base64
import gzip
import io
import re
import tarfile
from collections.abc import Callable, Mapping

from deploy_tools.artifact_retention import LAST_GOOD_TAG, PROD_TAG
from deploy_tools.forge_transport import (
    ForgeError,
    Response,
    Transport,
    _error_codes,
    _json,
)
from deploy_tools.forge_state import (
    ARTIFACT,
    MANIFEST_ACCEPT,
    REGISTRY,
    manifest_url,
    token_url,
)

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def require_first_run(
    prod: str | None, last_good: str | None, not_found: Callable[[str], str]
) -> None:
    """Accept an absent `prod` or `last-good` only on a first run, which has neither.

    No run deletes either tag once a run has written it, and GHCR has answered 404 for a tag
    that exists, so one tag that reads absent beside the other is a failed read, never a first
    run. The one state that holds `prod` alone is a first run whose `settle` has not tagged
    `last-good`, and nothing may promote over that either.

    Args:
        prod: the digest or commit `prod` names, or None when that tag reads absent.
        last_good: the digest `last-good` names, or None when that tag reads absent.
        not_found: the trace of a tag's latest 404 (`Registry.not_found`). The error names
            the absent tag's, so GitHub can trace the answer.

    Raises:
        ForgeError: exactly one of the two tags is absent.
    """
    if prod is None and last_good is not None:
        raise ForgeError(
            f"{PROD_TAG} reads absent while {LAST_GOOD_TAG} names {last_good}; no run "
            f"deletes {PROD_TAG}, so GHCR's 404 ({not_found(PROD_TAG)}) is a failed read"
        )
    if last_good is None and prod is not None:
        raise ForgeError(
            f"{LAST_GOOD_TAG} reads absent while {PROD_TAG} names {prod}; either GHCR's "
            f"404 ({not_found(LAST_GOOD_TAG)}) is a failed read, or the first run has not "
            f"tagged {LAST_GOOD_TAG} yet"
        )


def _trace(response: Response) -> str:
    """The `x-github-request-id` and `Date` of `response`, which GitHub traces an answer by."""
    request_id = response.headers.get("x-github-request-id", "none")
    date = response.headers.get("date", "none")
    return f"x-github-request-id {request_id}, date {date}"


def _head_digest(reference: str, response: Response) -> str:
    """The digest in a `HEAD` response for `reference`.

    Raises:
        ForgeError: any status but 200, or a 200 without a well-formed
            `Docker-Content-Digest` header.
    """
    if response.status != 200:
        raise ForgeError(f"HEAD {reference}: HTTP {response.status}")
    digest = response.headers.get("docker-content-digest", "")
    if not _DIGEST.fullmatch(digest):
        raise ForgeError(f"HEAD {reference}: no sha256 Docker-Content-Digest header")
    return digest


class Registry:
    """A read-only client for one repository on ghcr.io.

    It makes one token request per instance, on the first read, and caches the bearer token.
    """

    def __init__(
        self,
        transport: Transport,
        github_token: str | None,
        repository: str = ARTIFACT,
    ) -> None:
        """Holds the transport and the credential the token request presents.

        Args:
            transport: sends each request.
            github_token: the workflow's `GITHUB_TOKEN`, presented to GHCR's token endpoint.
                None or empty asks for an anonymous pull token, which a public package grants.
            repository: the `owner/name` of the package, lower-case as GHCR names it.
        """
        self._transport = transport
        self._github_token = github_token
        self.repository = repository
        self._bearer: str | None = None
        self._not_found: dict[str, str] = {}

    def _token(self) -> str:
        if self._bearer is not None:
            return self._bearer
        url = token_url(self.repository)
        headers = {}
        if self._github_token:
            basic = base64.b64encode(f"token:{self._github_token}".encode()).decode()
            headers["Authorization"] = f"Basic {basic}"
        response = self._transport("GET", url, headers)
        if response.status != 200:
            raise ForgeError(f"GHCR token request: HTTP {response.status}")
        body = _json(response, "GHCR token request")
        bearer = body.get("token") if isinstance(body, dict) else None
        if not isinstance(bearer, str):
            raise ForgeError("GHCR token request: the body has no token")
        self._bearer = bearer
        return bearer

    def _request(
        self, method: str, url: str, headers: Mapping[str, str] | None = None
    ) -> Response:
        """One registry request with the bearer token, asking for a new token once on a 401.

        GHCR's bearer is the presented credential, base64-encoded, or an anonymous stamp, so
        it lasts as long as the job's `GITHUB_TOKEN`. On a public package GHCR serves a read
        whatever a decodable bearer holds and answers 403 to one it cannot decode, so a 404 is
        never retried as an auth failure. A 404 does not prove a tag absent: GHCR has answered
        one for a tag that named the same digest just before and after.
        """
        response = self._transport(
            method, url, {**(headers or {}), "Authorization": f"Bearer {self._token()}"}
        )
        if response.status == 401:
            self._bearer = None
            response = self._transport(
                method,
                url,
                {**(headers or {}), "Authorization": f"Bearer {self._token()}"},
            )
        return response

    def _manifest_request(self, method: str, reference: str) -> Response:
        response = self._request(
            method,
            manifest_url(reference, self.repository),
            {"Accept": MANIFEST_ACCEPT},
        )
        if response.status == 404:
            self._not_found[reference] = _trace(response)
        return response

    def not_found(self, reference: str) -> str:
        """The `x-github-request-id` and `Date` of the latest 404 a read of `reference` got.

        `digest`, `manifest`, `tagged` and `bundle` return None on a 404, and the 404's
        headers stay here, so an error about the absent tag can name them.

        Returns:
            The trace, or `no 404 recorded` when no read of `reference` got a 404.
        """
        return self._not_found.get(reference, "no 404 recorded")

    def manifest(self, reference: str) -> dict | None:
        """The manifest `reference` names, parsed, or None when the registry has no such tag.

        HTTP 404, or any response carrying the registry error code `MANIFEST_UNKNOWN`, is
        absent.

        Raises:
            ForgeError: any other status, a body that is not a JSON object, or no answer.
        """
        found = self._manifest(reference)
        return None if found is None else found[0]

    def tagged(self, reference: str) -> tuple[dict, str] | None:
        """The manifest `reference` names and its digest, from one GET, or None when absent.

        The digest is the response's `Docker-Content-Digest`, so reading a tag's commit and
        its digest costs one request rather than a GET and a HEAD.

        Raises:
            ForgeError: as `manifest`, or a 200 without a well-formed digest header.
        """
        found = self._manifest(reference)
        if found is None:
            return None
        manifest, response = found
        digest = response.headers.get("docker-content-digest", "")
        if not _DIGEST.fullmatch(digest):
            raise ForgeError(
                f"manifest {reference}: no sha256 Docker-Content-Digest header"
            )
        return manifest, digest

    def _manifest(self, reference: str) -> tuple[dict, Response] | None:
        response = self._manifest_request("GET", reference)
        if response.status == 200:
            manifest = _json(response, f"manifest {reference}")
            if not isinstance(manifest, dict):
                raise ForgeError(f"manifest {reference}: the body is not a JSON object")
            return manifest, response
        if response.status == 404 or "MANIFEST_UNKNOWN" in _error_codes(response):
            return None
        raise ForgeError(f"manifest {reference}: HTTP {response.status}")

    def digest(self, reference: str) -> str | None:
        """The digest of the manifest `reference` names, from one `HEAD`, or None on a 404.

        Raises:
            ForgeError: any other status, a 200 without a well-formed `Docker-Content-Digest`
                header, or no answer.
        """
        response = self._manifest_request("HEAD", reference)
        return None if response.status == 404 else _head_digest(reference, response)

    def required_digest(self, reference: str) -> str:
        """The digest of the manifest `reference` names, from one `HEAD`, for a tag that exists.

        For a tag no run deletes once written, a 404 is a failed read. Its error names the
        response's `x-github-request-id` and `Date`, so GitHub can trace the answer.

        Raises:
            ForgeError: any status but 200, a 404 included, or as `digest` does.
        """
        response = self._manifest_request("HEAD", reference)
        if response.status == 404:
            raise ForgeError(f"HEAD {reference}: HTTP 404 ({_trace(response)})")
        return _head_digest(reference, response)

    def blob(self, digest: str) -> bytes:
        """The bytes of the blob `digest` names.

        GHCR answers with a redirect to its content host, which `urllib` follows.

        Raises:
            ForgeError: any status but 200, or no answer. A listed layer that is absent is
                an error, because its manifest names it.
        """
        url = f"https://{REGISTRY}/v2/{self.repository}/blobs/{digest}"
        response = self._request("GET", url)
        if response.status != 200:
            raise ForgeError(f"blob {digest}: HTTP {response.status}")
        return response.body

    def bundle(self, reference: str) -> dict[str, bytes] | None:
        """Every regular file in the bundle `reference` names, by its path from the bundle root.

        `flux push artifact` writes one layer, a gzipped tarball of the bundle directory, so
        the files are read out of that layer. `reference` is a tag or a `sha256:` digest.

        Returns:
            The files, or None when the registry has no such tag or digest.

        Raises:
            ForgeError: the manifest has no single layer, or the layer is not a gzipped
                tarball. Each read of the registry raises as `manifest` and `blob` do.
        """
        manifest = self.manifest(reference)
        if manifest is None:
            return None
        layers = manifest.get("layers")
        layer = layers[0] if isinstance(layers, list) and len(layers) == 1 else None
        digest = layer.get("digest") if isinstance(layer, dict) else None
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise ForgeError(f"manifest {reference}: not one layer with a digest")
        files: dict[str, bytes] = {}
        try:
            with tarfile.open(
                fileobj=io.BytesIO(self.blob(digest)), mode="r:gz"
            ) as tar:
                for member in tar.getmembers():
                    handle = tar.extractfile(member) if member.isfile() else None
                    if handle is not None:
                        files[member.name.removeprefix("./")] = handle.read()
        except (tarfile.TarError, gzip.BadGzipFile, EOFError, OSError) as err:
            raise ForgeError(f"bundle {reference}: {err}") from err
        return files
