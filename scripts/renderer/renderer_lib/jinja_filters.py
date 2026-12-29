"""The Ansible-dialect filters and the `search` test, with no ansible-core behind them.

`lib.guard_jinja_env.register_ansible_filters` registers these on every render guard's
environment and on the renderer's, so templates keep the names Ansible gives them.

DECIDED: reimplemented, not copied. ansible-core is GPL-3.0-or-later and this repo is MIT.

Each filter covers what the tree's templates call, and refuses an argument they do not.
`scripts/renderer/tests/manifests/test_renderer_filters.py` holds each to the value ansible-core
2.22 returned for the same call, and ADR-0028's literals hold the cluster subset.

Typical usage example:

    env.filters["to_uuid"] = filters.to_uuid
"""

import json
import os
import re
import uuid

# Ansible's fixed namespace for `to_uuid`. A template's stable id depends on this value.
UUID_NAMESPACE = uuid.UUID("361E6D51-FAEC-444A-9079-341386DA8E2E")


class FilterRefused(ValueError):
    """A filter that refused its input or an argument the tree does not use."""


def _text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "surrogateescape")
    return str(value)


def dirname(path: str) -> str:
    return os.path.dirname(path)


def mandatory(value: object, _msg: str | None = None) -> object:
    """`value` unchanged.

    A render guard's tracking Undefined judges an undefined name by itself, and the strict
    Undefined raises where a template uses the value. A template's message lands in `_msg`
    and is not shown: the Undefined's own error names the variable.
    """
    return value


def regex_replace(
    value: object = "",
    pattern: str = "",
    replacement: str = "",
    ignorecase: bool = False,
    multiline: bool = False,
    count: int = 0,
    mandatory_count: int = 0,
) -> str:
    """`re.subn` over `value`'s text, refusing a match count other than `mandatory_count`.

    Raises:
        FilterRefused: `mandatory_count` is set and the pattern matched another number of times.
    """
    text = _text(value)
    output, matches = re.subn(
        pattern, replacement, text, count=count, flags=_flags(ignorecase, multiline)
    )
    if mandatory_count and mandatory_count != matches:
        raise FilterRefused(
            f"regex_replace: {pattern!r} matched {matches} times, not {mandatory_count}"
        )
    return output


def search(
    value: object, pattern: str = "", ignorecase: bool = False, multiline: bool = False
) -> bool:
    """Whether `pattern` matches anywhere in `value`'s text."""
    return (
        re.search(pattern, _text(value), flags=_flags(ignorecase, multiline))
        is not None
    )


def _flags(ignorecase: bool, multiline: bool) -> re.RegexFlag:
    flags = re.RegexFlag(0)
    if ignorecase:
        flags |= re.IGNORECASE
    if multiline:
        flags |= re.MULTILINE
    return flags


def to_json(value: object, **kwargs) -> str:
    """`value` as JSON, holding plain data only, so a value the render lost refuses here.

    Raises:
        FilterRefused: `value` holds something JSON has no form for.
    """
    try:
        return json.dumps(value, **kwargs)
    except TypeError as exc:
        raise FilterRefused(f"to_json: {exc}") from exc


def to_uuid(value: object, namespace: uuid.UUID | str = UUID_NAMESPACE) -> str:
    """The UUIDv5 of `value`'s text, stable for one `value` and `namespace`."""
    if not isinstance(namespace, uuid.UUID):
        namespace = uuid.UUID(namespace)
    return str(uuid.uuid5(namespace, _text(value)))
