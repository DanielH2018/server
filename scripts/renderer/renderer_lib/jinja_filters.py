"""The Ansible-dialect filters and the `search` test, with no ansible-core behind them.

`environment.strict_env` registers these, so templates keep the names Ansible gives them.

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


# ansible-core 2.22's `to_bool` tables.
BOOLEANS_TRUE = frozenset({"yes", "true", "1", "on"})
BOOLEANS_FALSE = frozenset({"no", "false", "0", "off"})


def ansible_bool(value: object) -> bool:
    """Mirror Ansible's `bool` Jinja filter, `ansible.plugins.filter.core.to_bool`.

    It keeps `to_bool`'s tables because the templates' `| bool` was written against them: a string such
    as `"false"` reads as False, where Python's bool() and plain Jinja truthiness read any
    non-empty string as True. A stub that called bool() would agree on real booleans and
    disagree on exactly the strings the filter exists for.

    The filter is `to_bool`, NOT `module_utils.parsing.convert_bool.boolean` — that one serves
    module argument parsing and accepts `t`, `y`, `f`, `n` and any non-zero int. Mirroring
    `boolean` would render `'t'`, `'y'`, `2`, `-1` and `' True '` as True where Ansible's filter returns
    False. `to_bool` lowercases without stripping, stringifies
    ints (so `bool` lands in the tables), and coerces anything outside the tables with
    `value == 1` — a fallback it deprecates for removal in ansible-core 2.23. This mirrors the
    pinned filter's control flow, fallback included; the parity test flags the removal.
    """
    if isinstance(value, str):
        check = value.lower()
    elif isinstance(value, int):  # bool is an int
        check = str(value).lower()
    else:
        check = value
    try:
        if check in BOOLEANS_TRUE:
            return True
        if check in BOOLEANS_FALSE:
            return False
        return bool(check == 1)
    except TypeError:  # unhashable, e.g. a list or dict
        return False


def dirname(path: str) -> str:
    return os.path.dirname(path)


def mandatory(value: object, _msg: str | None = None) -> object:
    """`value` unchanged.

    The strict Undefined raises where a template uses the value. A template's message lands in
    `_msg` and is not shown: the Undefined's own error names the variable.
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
