"""The types the registry, the run loop and the HTTP fetchers pass between them.

`PushCheck` is one row of the check table, `Check` is one registry entry, `CheckResult` is what
evaluating one produces, and `CheckFn` is the signature every check body and every gate probe
shares. They live here rather than in
`check.py` so `registry.py` can name them without importing the run loop — the registry is a
leaf, and an import back into `check.py` would make the two mutually dependent.

`JsonValue` is the type of a parsed HTTP response. `bridge.net._get_json` returns it rather than
`Any`, so a check must narrow (`as_object`, `as_list`, or its own `isinstance`) before it
indexes, and a source that answers with the wrong shape fails where it is read. The alias is a
copy of `scripts/lib/json_types.py`: this role ships only its own files/ into the pod.

Stdlib only, like every module under files/.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from bridge.config import Config

if TYPE_CHECKING:
    # Annotation only: bridge.sources imports bridge.net, which imports this module.
    from bridge.sources import Sources

type JsonValue = (
    None | bool | int | float | str | list[JsonValue] | dict[str, JsonValue]
)
type JsonObject = dict[str, JsonValue]

# Every check body and every gate probe: the frozen config, and the sources it reads.
CheckFn = Callable[[Config, "Sources"], tuple[bool, str]]


class VerdictRecorder(Protocol):
    """Where `check.run_once` records each enabled row's verdict: `CheckExposition` in the pod."""

    def record(
        self, name: str, ok: bool, now: float, details: tuple[str, ...] = ()
    ) -> None: ...


class CheckResult(tuple[bool, str]):
    """What a check or a gate decided: `ok`, the message the run loop logs, and its members.

    A 2-tuple, so every `ok, msg = fn()` unpacking and every `== (False, "...")` comparison
    across the suite keeps working. `details` rides as an attribute, outside the tuple: the
    short names of the members that made the row fail (an indexer, a drive, an R2 arm), which
    the exporter serves as `homelab_check_detail` series for the alert summary to name.

    A detail must be stable across cycles: a member's name, never a count, age or percentage,
    because each distinct value is a new Prometheus series. The constructor sorts, dedupes and
    caps them, so a caller passes every member it has. A body that returns a plain
    `(bool, str)` has no details, and its summary falls back to its category text.

    Attributes:
      details: The failing members' short names, sorted, at most `DETAILS_MAX`, each at most
        `DETAIL_MAXLEN` characters.
    """

    DETAILS_MAX = 5
    DETAIL_MAXLEN = 64

    details: tuple[str, ...]

    def __new__(cls, ok: bool, msg: str, details: Iterable[str] = ()) -> "CheckResult":
        result = super().__new__(cls, (ok, msg))
        names = {" ".join(d.split())[: cls.DETAIL_MAXLEN] for d in details}
        result.details = tuple(sorted(n for n in names if n))[: cls.DETAILS_MAX]
        return result

    @classmethod
    def of(cls, result: tuple[bool, str]) -> "CheckResult":
        """`result` itself when it is a CheckResult, else a CheckResult with no details."""
        return result if isinstance(result, CheckResult) else cls(*result)

    @property
    def ok(self) -> bool:
        return self[0]

    @property
    def msg(self) -> str:
        return self[1]


@dataclass(frozen=True)
class Check:
    """One entry in the check registry `registry.build_checks` returns.

    Attributes:
      name: The check's own name — what CHECKS_ONLY/CHECKS_SKIP and the gate sets refer to.
      fn: The check body. Takes the frozen `Config` and the `Sources`, and returns (ok, msg).
      gate: The row's `gate` column. A reachability gate's name (`b2_reachable`, `wan_reachable`)
        skips this row while that gate row reads down, and any other value skips nothing.
        `check.run_once` reads it, so the gate sets are never stated twice.
    """

    name: str
    fn: CheckFn
    gate: str | None = None


@dataclass(frozen=True)
class PushCheck:
    """One row of `check_table.CHECKS`: a check or gate.

    Every field but `fn` must be written as a LITERAL in the table. The deploy reads the table
    with `scripts/renderer/template_filters/py_table.py`, which parses `check_table.py` rather
    than running it, and keeps only the keyword arguments whose value is a literal. `fn` is the
    one it drops.

    Attributes:
      name: The check's own name — what CHECKS_ONLY/CHECKS_SKIP and the gate sets refer to.
      fn: The check body, or the gate's probe for a row with `is_gate`.
      gate: The gate whose outage suppresses this check (`b2_reachable`, `wan_reachable`),
        `prometheus` for a row that reads Prometheus and sits under `EXPORTER_DEPENDENT`, or
        `startup_grace` for a reach-out check with no gate. The rules of `startup_grace`
        rows, of both reachability gates and of their dependents carry `for: 10m`. One value
        per row.
      is_gate: This row is one of the two reachability gates, which `check.run_once`
        evaluates first.
      critical: The row's rule carries `severity: critical` and mails as well as posts.
      runbook: The docs page slug the rule's `runbook_url` links to. On `alert-runbooks` the
        URL adds the alert name, lowercased, as its anchor. None means the rule has no
        `runbook_url`.
    """

    name: str
    fn: CheckFn
    gate: str | None = None
    is_gate: bool = False
    critical: bool = False
    runbook: str | None = None


def as_object(value: JsonValue, what: str) -> JsonObject:
    """`value` as a JSON object, or `RuntimeError` naming `what` and the type received."""
    if not isinstance(value, dict):
        raise RuntimeError(
            "%s: expected a JSON object, got %s" % (what, type(value).__name__)
        )
    return value


def as_list(value: JsonValue, what: str) -> list[JsonValue]:
    """`value` as a JSON array, or `RuntimeError` naming `what` and the type received."""
    if not isinstance(value, list):
        raise RuntimeError(
            "%s: expected a JSON array, got %s" % (what, type(value).__name__)
        )
    return value


def as_object_list(value: JsonValue, what: str) -> list[JsonObject]:
    """`value` as a JSON array whose every entry is an object, or `RuntimeError` naming `what`."""
    return [
        as_object(entry, "%s[%d]" % (what, i))
        for i, entry in enumerate(as_list(value, what))
    ]


def optional_object(value: JsonValue, what: str) -> JsonObject | None:
    """`value` as a JSON object, `None` when it is JSON null, or `RuntimeError` otherwise.

    For the verdict functions that take `dict | None` and report a missing payload themselves.
    """
    return None if value is None else as_object(value, what)
