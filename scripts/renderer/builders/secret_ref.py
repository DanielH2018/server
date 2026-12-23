"""`SecretRef`: a secret value a builder may interpolate and nothing else.

A builder reads every key of `secrets/secrets.yml` as a `SecretRef` that holds a token. The
parent swaps in the mode's stub or sentinel after the build, and Flux the real value for
a sentinel, so a transform of one ships a value the secret never had. A builder is held to
interpolation by this type, which fails a direct misuse with a `TypeError` at its line, and
by `isolation.run_builder`, which compares two builds for what the text does afterwards. A
payload template renders in the builder's child, so that comparison covers it too.

Typical usage example:

    ctx = wrap(ctx, secret_store.names())
    url = f"redis://:{ctx['redis_password']}@redis:6379"
"""

from collections.abc import Collection, Mapping
from typing import Any, ClassVar, final


@final
class SecretRef:
    """One secret's render value as a builder reads it: a token for the stub or sentinel.

    A bare f-string field gives the value, and nothing else does. The type is no `str` and
    defines no other operation, so Python raises `TypeError` on a string method, `+`, an
    ordering, a slice, iteration, `len()` and hashing. `str()`, a format spec, a truth test
    and `==` would succeed on any object, so each raises here. `str()` raising also closes
    `"%s" % ref` and `map(str, refs)`, in a builder and in any function one is passed to.

    `format(ref)` and `"{}".format(ref)` reach the value the way an f-string does, and no
    method here can tell them apart. `isolation.run_builder` checks the text they return.

    The value sits in a name-mangled slot, so `ref._value` and `attrgetter("_value")` raise
    `AttributeError`. `__getstate__` raises, which refuses `pickle`, `copy` and `deepcopy`,
    and `object.__getstate__(ref)` returns `None`.
    """

    __slots__ = ("__value",)
    # object.__getstate__ reads the slots it lists from here, and CPython requires a list.
    __slotnames__: ClassVar[list[str]] = []

    def __init__(self, value: str) -> None:
        self.__value = value

    def __str__(self) -> str:
        raise TypeError(
            "a secret is interpolated in an f-string, never passed to str()"
        )

    def __format__(self, spec: str) -> str:
        if spec:
            raise TypeError("a secret is interpolated with no format spec")
        return self.__value

    def __bool__(self) -> bool:
        raise TypeError("a builder must not branch on a secret's value")

    def __eq__(self, other: object) -> bool:
        raise TypeError("a builder must not compare a secret's value")

    def __getstate__(self) -> object:
        raise TypeError("a secret is never pickled or copied")


def wrap(ctx: Mapping[str, Any], keys: Collection[str]) -> dict[str, Any]:
    """`ctx` with the string value of each name in `keys` as a `SecretRef`."""
    return {
        name: SecretRef(value) if name in keys and isinstance(value, str) else value
        for name, value in ctx.items()
    }


def unwrap(ctx: Mapping[str, Any]) -> dict[str, Any]:
    """`ctx` with each `SecretRef` that `wrap` made as its string, for a template to read."""
    return {
        name: f"{value}" if isinstance(value, SecretRef) else value
        for name, value in ctx.items()
    }


def plain(value: object) -> object:
    """`value` as JSON holds it, with every `SecretRef` in it as its string.

    Each type is matched exactly, so a subclass a builder defines decides nothing about how
    its documents are written.

    Raises:
        TypeError: `value` holds a type other than a dict with text keys, a list, a tuple,
            text, a number, a boolean, None or a `SecretRef`.
    """
    kind = type(value)
    if kind is SecretRef:
        return f"{value}"
    if isinstance(value, dict) and kind is dict:
        data = {}
        for key, item in value.items():
            if type(key) is not str:
                raise TypeError(f"a manifest key is text, not {type(key).__name__}")
            data[key] = plain(item)
        return data
    if isinstance(value, list | tuple) and kind in (list, tuple):
        return [plain(item) for item in value]
    if value is None or kind in (str, int, float, bool):
        return value
    raise TypeError(
        f"a builder returns dicts, lists, text, numbers and booleans, not {kind.__name__}"
    )
