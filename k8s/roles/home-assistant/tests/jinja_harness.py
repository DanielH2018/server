"""Render Home Assistant custom_templates macros in a runtime-free Jinja2 environment that
faithfully mirrors the handful of HA filter overrides the macros use.

HA's template engine IS Jinja2 (an ImmutableSandboxedEnvironment) but HA replaces several stock
filters with its own `forgiving_*` versions. The bedroom macros use float / int / round / bool;
this shim reproduces HA's semantics for exactly those, so the unit tests agree with production.

The load-bearing one: HA's `round` (forgiving_round) uses Python's banker's rounding
(round-half-to-EVEN) and returns an int at precision 0. Jinja's STOCK `round` rounds half away
from zero and returns a float. fan.jinja's level math lands on .5 midpoints by design, so this
difference would silently corrupt the tests if we used a bare Jinja2 env. Like HA, a bare
`round`, `float` or `int` on a non-number, or a bare `bool` on a non-boolean, raises; only a
call with `default=` survives one. Pinned by test_ha_round_semantics.py.
"""

import json
import math
from datetime import timezone
from functools import lru_cache
from numbers import Number
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, Template
from jinja2.filters import do_int

_MACRO_DIR = Path(__file__).resolve().parent.parent / "files" / "custom_templates"
_SENTINEL: Any = object()


def _forgiving_float(value, default=_SENTINEL):
    try:
        return float(value)
    except ValueError, TypeError:
        if default is _SENTINEL:
            raise ValueError(f"float got invalid input '{value}'") from None
        return default


def _forgiving_int(value, default=_SENTINEL, base=10):
    result = do_int(value, default=default, base=base)
    if result is _SENTINEL:
        raise ValueError(f"int got invalid input '{value}'")
    return result


def _forgiving_round(value, precision=0, method="common", default=_SENTINEL):
    try:
        value = float(value)
        if method == "ceil":
            value = math.ceil(value * 10**precision) / 10**precision
        elif method == "floor":
            value = math.floor(value * 10**precision) / 10**precision
        elif method == "half":
            value = round(value * 2) / 2
        else:  # "common" -> Python round = banker's rounding, matching HA
            value = round(value, precision)
        return int(value) if precision == 0 else value
    except ValueError, TypeError:
        if default is _SENTINEL:
            raise ValueError(f"round got invalid input '{value}'") from None
        return default


_TRUE = {"true", "yes", "on", "enable", "1"}
_FALSE = {"false", "no", "off", "disable", "0"}


def _forgiving_bool(value, default=_SENTINEL):
    if isinstance(value, bool):
        return value
    if isinstance(value, Number):
        return value != 0
    if isinstance(value, str):
        s = value.strip().lower()
        if s in _TRUE:
            return True
        if s in _FALSE:
            return False
    if default is _SENTINEL:
        raise ValueError(f"bool got invalid input '{value}'")
    return default


@lru_cache(maxsize=None)
def _env() -> Environment:
    env = Environment(loader=FileSystemLoader(str(_MACRO_DIR)))
    env.filters["float"] = _forgiving_float
    env.filters["int"] = _forgiving_int
    env.filters["round"] = _forgiving_round
    env.filters["bool"] = _forgiving_bool
    env.filters["to_json"] = json.dumps
    env.filters["from_json"] = json.loads
    # The harness's local zone is UTC, whatever zone the machine running the tests is in.
    env.filters["as_local"] = lambda value: value.astimezone(timezone.utc)
    return env


@lru_cache(maxsize=None)
def _wrapper(source: str) -> Template:
    return _env().from_string(source)


def render_macro(file: str, macro: str, *args, **kwargs) -> str:
    """Render `{% from file import macro %}{{ macro(*args, **kwargs) }}` and return the stripped result.

    Python scalars are passed as native Jinja context variables (so floats stay floats and bools
    stay bools). Positional args are passed positionally; keyword args let a test set one of the
    macro's keyword-default parameters (e.g. outdoor_pm10=80) without listing the ones before it.
    """
    ctx = {f"a{i}": v for i, v in enumerate(args)}
    ctx.update({f"k_{k}": v for k, v in kwargs.items()})
    pos = ", ".join(f"a{i}" for i in range(len(args)))
    kw = ", ".join(f"{k}=k_{k}" for k in kwargs)
    call = ", ".join(p for p in (pos, kw) if p)
    template = _wrapper(
        "{%% from '%s' import %s %%}{{ %s(%s) }}" % (file, macro, macro, call)
    )
    return template.render(**ctx).strip()


def render_template(source: str, **ctx) -> str:
    """Render an HA template string from the config against the macro env and return it stripped.

    The caller passes the HA globals the template reads (states, state_attr, now, ...) as `ctx`.
    """
    return _env().from_string(source).render(**ctx).strip()
