"""The slice of `airflow.sdk` the DAGs call; Airflow itself is only in the role's image."""

from collections.abc import Callable, Mapping
from typing import TypedDict, overload

class AssetAll: ...
class BaseOperatorLink: ...

class Asset:
    def __init__(self, uri: str) -> None: ...
    def __and__(self, other: Asset) -> AssetAll: ...

class Param:
    def __init__(self, default: object = ..., **schema: object) -> None: ...

class RuntimeTaskInstance:
    try_number: int
    max_tries: int

class Context(TypedDict):
    ti: RuntimeTaskInstance

class XComArg:
    def __rshift__(self, other: XComArg) -> XComArg: ...
    def __rrshift__(self, other: list[XComArg]) -> XComArg: ...

def get_current_context() -> Context: ...
@overload
def task(python_callable: Callable[..., object], /) -> Callable[..., XComArg]: ...
@overload
def task(
    *, outlets: list[Asset] = ..., executor_config: Mapping[str, object] = ...
) -> Callable[[Callable[..., object]], Callable[..., XComArg]]: ...
def dag(
    *,
    dag_id: str,
    schedule: object,
    start_date: object,
    catchup: bool = ...,
    max_active_runs: int = ...,
    default_args: Mapping[str, object] = ...,
    params: Mapping[str, Param] = ...,
    tags: list[str] = ...,
) -> Callable[[Callable[[], None]], Callable[[], object]]: ...
