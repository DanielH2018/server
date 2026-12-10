"""`SecretRef`: a secret value a builder may interpolate and nothing else.

A builder reads every key of `secrets/secrets.yml` as a `SecretRef`. Placeholder mode puts a
sentinel in each one, and Flux substitutes the real value for it after the render, so any
transform of the sentinel ships a value the secret never had. A template is held to
interpolation by rule 5 of `secret_checks.py`, which reads its syntax tree. A builder is
held to it by this type.

Typical usage example:

    ctx = wrap(ctx, secret_keys())
    url = f"redis://:{ctx['redis_password']}@redis:6379"
"""

from collections.abc import Collection, Mapping
from typing import Any, final


@final
class SecretRef:
    """One secret's render value: the mode's stub or its sentinel.

    `str(ref)` and a bare f-string field give the value. The type is no `str` and defines no
    other operation, so Python raises `TypeError` on a string method, `+`, an ordering, a
    format spec, a slice, iteration, `len()` and hashing. A truth test and `==` would
    succeed on any object, so each raises here.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def __str__(self) -> str:
        return self._value

    def __bool__(self) -> bool:
        raise TypeError("a builder must not branch on a secret's value")

    def __eq__(self, other: object) -> bool:
        raise TypeError("a builder must not compare a secret's value")


def wrap(ctx: Mapping[str, Any], keys: Collection[str]) -> dict[str, Any]:
    """`ctx` with the string value of each name in `keys` as a `SecretRef`."""
    return {
        name: SecretRef(value) if name in keys and isinstance(value, str) else value
        for name, value in ctx.items()
    }


def unwrap(ctx: Mapping[str, Any]) -> dict[str, Any]:
    """`ctx` with each `SecretRef` that `wrap` made as its string, for a template to read."""
    return {
        name: str(value) if isinstance(value, SecretRef) else value
        for name, value in ctx.items()
    }


def plain(value: object) -> object:
    """`value` with every `SecretRef` in it as its string, for a writer of the final text."""
    if isinstance(value, SecretRef):
        return str(value)
    if isinstance(value, Mapping):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [plain(item) for item in value]
    return value
