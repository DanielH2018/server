"""The fields the lander reads from a PR's JSON, typed once where `gh_json` returns them.

WHY. `gh_json` returns a `JsonValue`, and the lander read it as a dict of `Any`, so pyright checked
nothing about a `.get` chain on it. Each reader here narrows one shape at the boundary:

- `parse_view`: `gh pr view --json <fields>`, which `Landing.view` returns. `rest_filter`
  gives the same shape from the REST pull object for the fields REST carries.
- `parse_file` / `parse_review`: an entry of the REST `pulls/<n>/files` and `pulls/<n>/reviews`
  listings, which the landing policy reads.

Every key is optional, because a `gh pr view` answer carries only the fields asked for. A field
of the wrong type raises `ValueError` naming the field, which `Landing.view` reports as
unparseable gh output followed by that text. A
string field that is JSON `null` reads as `""`: every caller already treats the two alike.
A top-level view field `PrView` does not declare raises `KeyError`, because pyright reports
`view["x"]` for an undeclared key but not `view.get("x")`, which would read `None` forever. A
new read therefore starts by adding its field here. Nested fields the lander does not read are
dropped.
"""

from typing import Required, TypedDict

from lib.json_types import JsonObject, JsonValue, as_object, as_object_list


class Login(TypedDict, total=False):
    login: str


class Commit(TypedDict, total=False):
    oid: str


class Milestone(TypedDict, total=False):
    # Names the branch that owns a session milestone (`findings_lib/milestone.py:branch_of`).
    description: str


class CommitMessage(TypedDict, total=False):
    messageHeadline: str
    messageBody: str


class ChangedFile(TypedDict, total=False):
    path: Required[str]
    # `ADDED`, `MODIFIED`, `DELETED`, ...; absent when `gh` gave none.
    changeType: str


class PrView(TypedDict, total=False):
    """The `gh pr view --json` fields the lander asks for."""

    author: Login | None
    baseRefName: str
    body: str
    changedFiles: int
    commits: list[CommitMessage]
    files: list[ChangedFile]
    headRefName: str
    headRefOid: str
    isCrossRepository: bool
    isDraft: bool
    mergeCommit: Commit | None
    mergeStateStatus: str
    mergeable: str
    milestone: Milestone | None
    reviewDecision: str
    state: str
    title: str


class PrFile(TypedDict, total=False):
    """An entry of the REST `pulls/<n>/files` listing."""

    filename: str
    previous_filename: str
    # added, removed, modified, renamed, copied, changed or unchanged.
    status: str
    # The blob at the PR head; absent when GitHub sends none.
    sha: str


class PrReview(TypedDict, total=False):
    """An entry of the REST `pulls/<n>/reviews` listing."""

    user: Login | None
    state: str
    submitted_at: str
    commit_id: str


# REST's `mergeable` is null until GitHub computes it, which `gh pr view` calls UNKNOWN.
_REST = {
    "body": '.body // ""',
    "headRefName": ".head.ref",
    "headRefOid": ".head.sha",
    "isDraft": ".draft",
    "mergeable": (
        'if .mergeable == null then "UNKNOWN" elif .mergeable then "MERGEABLE" '
        'else "CONFLICTING" end'
    ),
    "milestone": ".milestone | if . == null then null else {description} end",
    "state": (
        'if .merged then "MERGED" elif .state == "closed" then "CLOSED" else "OPEN" end'
    ),
}


def rest_filter(fields: str) -> str | None:
    """The jq filter that turns a REST pull object into a `gh pr view --json <fields>` answer.

    `gh pr view` is a GraphQL query, and GraphQL has its own hourly quota. A read the landing
    repeats, such as the merge wait's poll, asks REST instead.

    Returns:
        The filter, or None when REST's pull object lacks one of `fields`.
    """
    names = fields.split(",")
    if not all(name in _REST for name in names):
        return None
    return "{" + ", ".join(f"{name}: ({_REST[name]})" for name in names) + "}"


def _str(value: JsonValue, what: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{what}: expected a string, got {type(value).__name__}")
    return value


def _changed_file(value: JsonValue, i: int) -> ChangedFile:
    obj = as_object(value, f"files[{i}]")
    out: ChangedFile = {"path": _str(obj.get("path"), f"files[{i}].path")}
    if "changeType" in obj:
        out["changeType"] = _str(obj.get("changeType"), f"files[{i}].changeType")
    return out


def _login(value: JsonValue, what: str) -> Login | None:
    if value is None:
        return None
    obj = as_object(value, what)
    return {"login": _str(obj.get("login"), f"{what}.login")}


def parse_view(obj: JsonObject) -> PrView:
    """The fields of a `gh pr view --json` answer the lander reads, each type-checked.

    Raises:
        KeyError: `obj` carries a field `PrView` does not declare, so a caller asked gh for a
            field no parser here reads.
        ValueError: a field has the wrong type.
    """
    unknown = sorted(set(obj) - PrView.__optional_keys__)
    if unknown:
        raise KeyError(
            f"PrView declares no field {', '.join(unknown)}; add it to pr_json.py"
        )
    view: PrView = {}
    if "author" in obj:
        view["author"] = _login(obj["author"], "author")
    if "changedFiles" in obj:
        count = obj["changedFiles"]
        if not isinstance(count, int) or isinstance(count, bool):
            raise ValueError(f"changedFiles: expected an integer, got {count!r}")
        view["changedFiles"] = count
    if "commits" in obj:
        view["commits"] = [
            {
                "messageHeadline": _str(
                    c.get("messageHeadline"), f"commits[{i}].messageHeadline"
                ),
                "messageBody": _str(c.get("messageBody"), f"commits[{i}].messageBody"),
            }
            for i, c in enumerate(as_object_list(obj["commits"], "commits"))
        ]
    if "files" in obj:
        view["files"] = [
            _changed_file(f, i)
            for i, f in enumerate(as_object_list(obj["files"], "files"))
        ]
    if "isCrossRepository" in obj:
        cross = obj["isCrossRepository"]
        if not isinstance(cross, bool):
            raise ValueError(f"isCrossRepository: expected a boolean, got {cross!r}")
        view["isCrossRepository"] = cross
    if "isDraft" in obj:
        draft = obj["isDraft"]
        if not isinstance(draft, bool):
            raise ValueError(f"isDraft: expected a boolean, got {draft!r}")
        view["isDraft"] = draft
    if "mergeCommit" in obj:
        commit = obj["mergeCommit"]
        view["mergeCommit"] = (
            None
            if commit is None
            else {
                "oid": _str(
                    as_object(commit, "mergeCommit").get("oid"), "mergeCommit.oid"
                )
            }
        )
    if "baseRefName" in obj:
        view["baseRefName"] = _str(obj["baseRefName"], "baseRefName")
    if "body" in obj:
        view["body"] = _str(obj["body"], "body")
    if "headRefName" in obj:
        view["headRefName"] = _str(obj["headRefName"], "headRefName")
    if "headRefOid" in obj:
        view["headRefOid"] = _str(obj["headRefOid"], "headRefOid")
    if "mergeStateStatus" in obj:
        view["mergeStateStatus"] = _str(obj["mergeStateStatus"], "mergeStateStatus")
    if "mergeable" in obj:
        view["mergeable"] = _str(obj["mergeable"], "mergeable")
    if "milestone" in obj:
        held = obj["milestone"]
        view["milestone"] = (
            None
            if held is None
            else {
                "description": _str(
                    as_object(held, "milestone").get("description"),
                    "milestone.description",
                )
            }
        )
    if "reviewDecision" in obj:
        view["reviewDecision"] = _str(obj["reviewDecision"], "reviewDecision")
    if "state" in obj:
        view["state"] = _str(obj["state"], "state")
    if "title" in obj:
        view["title"] = _str(obj["title"], "title")
    return view


def parse_file(obj: JsonObject) -> PrFile:
    """A REST changed-file entry: its path, its status and blob, and a rename's old path.

    Raises:
        ValueError: the entry has no status. The import-shape rules skip some checks for a
            removed file and run others only for an added one, so a guessed status could
            skip a check.
    """
    entry: PrFile = {
        "filename": _str(obj.get("filename"), "filename"),
        "status": _str(obj.get("status"), "status"),
    }
    if not entry["status"]:
        raise ValueError("status: missing")
    if "previous_filename" in obj:
        entry["previous_filename"] = _str(obj["previous_filename"], "previous_filename")
    if obj.get("sha") is not None:
        entry["sha"] = _str(obj["sha"], "sha")
    return entry


def touched_paths(files: list[PrFile]) -> list[str]:
    """Every path `files` names, each rename's old path beside its new one."""
    names = [(f.get("filename"), f.get("previous_filename")) for f in files]
    return [path for pair in names for path in pair if path]


def parse_review(obj: JsonObject) -> PrReview:
    """A REST review entry: who submitted it, its verdict, when, and on which commit."""
    return {
        "user": _login(obj.get("user"), "user"),
        "state": _str(obj.get("state"), "state"),
        "submitted_at": _str(obj.get("submitted_at"), "submitted_at"),
        "commit_id": _str(obj.get("commit_id"), "commit_id"),
    }
