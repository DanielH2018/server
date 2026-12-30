"""One Backblaze B2 native-API session: authorize, list a prefix, delete a version, set a retention.

ERRORS. Every non-2xx raises `B2Error` carrying B2's own `code`. A listing refused mid-way by
`transaction_cap_exceeded` therefore never reads as a complete prefix. A listing page with no
`files` list and a listed file with no length raise it too, so neither reads as empty.

TRANSPORT. `urllib`, in-process. The application key and the session token travel in request
headers inside this process, so no argv exists for `ps` to show.

CREDENTIALS stay with the caller. This module reads neither the environment nor `sops`.

NOT THE BRIDGE. monitor-bridge authorizes against B2 with its own client in
`k8s/roles/monitor-bridge/files/checks/b2.py`, on purpose: its gate needs a billed HTTP
error kept apart from an unbilled transport failure, which `B2Error` merges. The `DECIDED:`
marker on `b2_authorize_data` there has the reasoning.
"""

import base64
import json
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import NamedTuple

# v4: B2 refuses an earlier version for a key created with v4's `bucketIds`, as the CLI does.
API_VERSION = "v4"
AUTHORIZE_URL = f"https://api.backblazeb2.com/b2api/{API_VERSION}/b2_authorize_account"
PAGE_SIZE = 1000

# (url, headers, JSON payload or None for a GET, timeout) -> the parsed JSON response.
Transport = Callable[[str, dict[str, str], dict | None, float], dict]


class BucketLock(NamedTuple):
    """A bucket's Object Lock setting, as `b2_list_buckets` reports it.

    Attributes:
        readable: whether the key may read the setting, which takes `readBucketRetentions`.
        enabled: whether Object Lock is on.
        default_retention: the mode of the bucket's default retention, "" when it has none.
    """

    readable: bool
    enabled: bool
    default_retention: str


def parse_bucket_lock(bucket: dict) -> BucketLock:
    """The lock setting of one `b2_list_buckets` entry."""
    lock = bucket.get("fileLockConfiguration") or {}
    value = lock.get("value") or {}
    mode = (value.get("defaultRetention") or {}).get("mode")
    return BucketLock(
        readable=lock.get("isClientAuthorizedToRead") is True,
        enabled=value.get("isFileLockEnabled") is True,
        default_retention="" if mode in (None, "none") else str(mode),
    )


class B2Error(Exception):
    """A B2 call that failed: transport, a non-2xx status, or a body this client cannot read.

    `code` is B2's own error code (`transaction_cap_exceeded`, `unauthorized`, ...) when the
    response carried one, so a caller can tell a refused transaction cap from a missing bucket.
    """

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


def file_length(entry: dict) -> int:
    """The bytes of one listed file. An explicit 0 is valid: B2 sends it for a hide marker.

    Raises:
        B2Error: the entry carries neither `contentLength` nor `size`.
    """
    length = entry.get("contentLength")
    if length is None:
        length = entry.get("size")
    if length is None:
        raise B2Error(f"B2 listed {entry.get('fileName')} with no length")
    return int(length)


def http_json(
    url: str, headers: dict[str, str], payload: dict | None, timeout: float
) -> dict:
    """POST `payload` as JSON (or GET when it is None) and parse the response."""
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers = {**headers, "Content-Type": "application/json"}
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
    except urllib.error.HTTPError as exc:
        # An HTTPError owns the open response; unclosed it raises a ResourceWarning wherever GC
        # runs.
        with exc:
            raw = exc.read()
        try:
            err = json.loads(raw)
        except ValueError:
            err = {}
        code = err.get("code") if isinstance(err, dict) else None
        message = err.get("message") if isinstance(err, dict) else None
        raise B2Error(
            f"HTTP {exc.code} from {url.rsplit('/', 1)[-1]}: "
            f"{code or ''} {message or raw.decode(errors='replace')[:200]}".strip(),
            code=code,
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise B2Error(f"B2 request failed: {exc}") from None
    try:
        return json.loads(body)
    except ValueError:
        # A non-JSON 2xx is a proxy, DNS or truncation problem, so show the body verbatim.
        raise B2Error(
            "B2 returned a non-JSON body: " + body.decode(errors="replace")[:200]
        ) from None


class B2Session:
    """An authorized B2 session. Construction makes the `b2_authorize_account` call.

    `bucket_id` is set when the key is scoped to exactly one bucket and None otherwise. Only a caller that
    accepts an account-wide key resolves a bucket by name, through `lookup_bucket`.

    `class_c` counts every Class C transaction made (authorize, bucket lookup, list pages).
    """

    def __init__(
        self,
        key_id: str,
        app_key: str,
        *,
        timeout: float = 120,
        transport: Transport = http_json,
    ) -> None:
        self._transport = transport
        self.timeout = timeout
        basic = base64.b64encode(f"{key_id}:{app_key}".encode()).decode()
        auth = transport(
            AUTHORIZE_URL, {"Authorization": f"Basic {basic}"}, None, timeout
        )
        storage = (auth.get("apiInfo") or {}).get("storageApi") or {}
        allowed = storage.get("allowed") or {}
        api_url = storage.get("apiUrl")
        token = auth.get("authorizationToken")
        if not api_url or not token:
            raise B2Error("B2 authorize returned no apiUrl/authorizationToken")
        self.api_url = api_url.rstrip("/")
        self.token = token
        self.account_id = auth.get("accountId", "")
        buckets = allowed.get("buckets") or []
        self.bucket_id = buckets[0].get("id") if len(buckets) == 1 else None
        self.capabilities = allowed.get("capabilities") or []
        self.class_c = 1

    def _call(self, api: str, payload: dict) -> dict:
        return self._transport(
            f"{self.api_url}/b2api/{API_VERSION}/{api}",
            {"Authorization": self.token},
            payload,
            self.timeout,
        )

    def lookup_bucket(self, name: str) -> str:
        """Resolve `name` to a bucket id and make it this session's bucket."""
        self.class_c += 1
        listed = self._call(
            "b2_list_buckets", {"accountId": self.account_id, "bucketName": name}
        )
        buckets = listed.get("buckets") or []
        if not buckets:
            raise B2Error(f"B2 has no bucket named {name}")
        self.bucket_id = buckets[0]["bucketId"]
        return self.bucket_id

    def list_files(
        self, prefix: str, *, versions: bool = False, max_pages: int | None = None
    ) -> list[dict]:
        """Every file under `prefix`, one Class C per 1,000 returned.

        `versions=True` lists every version (`b2_list_file_versions`, newest first per name,
        hide markers included); otherwise only current names (`b2_list_file_names`). A listing
        that has not finished after `max_pages`, or a page with no `files` list, raises rather
        than returning a partial view.
        """
        if not self.bucket_id:
            raise B2Error(
                "no bucket: the key is not bucket-scoped and none was looked up"
            )
        api = "b2_list_file_versions" if versions else "b2_list_file_names"
        out: list[dict] = []
        start_name = start_id = None
        pages = 0
        while max_pages is None or pages < max_pages:
            payload: dict = {
                "bucketId": self.bucket_id,
                "prefix": prefix,
                "maxFileCount": PAGE_SIZE,
            }
            if start_name:
                payload["startFileName"] = start_name
            if start_id:
                payload["startFileId"] = start_id
            pages += 1
            self.class_c += 1
            page = self._call(api, payload)
            files = page.get("files")
            if not isinstance(files, list):
                raise B2Error(f"{api} returned a page with no files list")
            out.extend(files)
            start_name = page.get("nextFileName")
            start_id = page.get("nextFileId") if versions else None
            if not start_name and not start_id:
                return out
        raise B2Error(
            f"listing {prefix} did not finish within {max_pages} pages; refusing to act on a "
            "partial view of the prefix"
        )

    def delete(
        self, file_name: str, file_id: str, *, bypass_governance: bool = False
    ) -> None:
        """Remove one file version. Class A, which B2 does not meter.

        `bypass_governance` removes a version under a governance retention, which B2 allows
        only for a key holding `bypassGovernance`.
        """
        payload: dict[str, str | bool] = {"fileName": file_name, "fileId": file_id}
        if bypass_governance:
            payload["bypassGovernance"] = True
        self._call("b2_delete_file_version", payload)

    def bucket_lock(self) -> BucketLock:
        """The session bucket's Object Lock setting. Class C."""
        if not self.bucket_id:
            raise B2Error(
                "no bucket: the key is not bucket-scoped and none was looked up"
            )
        self.class_c += 1
        listed = self._call(
            "b2_list_buckets",
            {"accountId": self.account_id, "bucketId": self.bucket_id},
        )
        buckets = listed.get("buckets") or []
        if not buckets:
            raise B2Error(f"B2 lists no bucket with id {self.bucket_id}")
        return parse_bucket_lock(buckets[0])

    def set_retention(
        self, file_name: str, file_id: str, mode: str, until_ms: int
    ) -> None:
        """Set one file version's retention. Class A, which B2 does not meter.

        B2 refuses to shorten a governance retention unless the key holds `bypassGovernance`
        and the call asks for it, which this call never does.
        """
        self._call(
            "b2_update_file_retention",
            {
                "fileName": file_name,
                "fileId": file_id,
                "fileRetention": {"mode": mode, "retainUntilTimestamp": until_ms},
            },
        )
