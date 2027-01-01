"""The parsed form of `k8s/services.yml`'s `containers_list`, built once at the read.

`parse_containers_list` is the one place a malformed entry is caught. `render_guard.k8s_services`
calls it. Every template filter under `scripts/renderer/template_filters/` and
every Python reader of the list takes its result. So no filter re-checks an entry's shape, and one
bad entry fails the read rather than being skipped by one filter and crashing another.

`service_model` builds a pydantic model naming every key an entry may carry, so a
misspelt key fails the read with its name rather than being ignored. The model only validates: the
`ContainerEntry` handed on is built from the YAML mapping itself, so no default, coercion or key
order of the model's reaches a template.

`ContainerEntry` is a `dict`, not a frozen dataclass. Templates read an entry through dot
access, `| default`, `in` and `tojson`, and a role default's Jinja expands inside
an entry's values, so a type that was not a mapping would change what the roles render.
`lib.k8s_context.resolve_vars` rebuilds an entry as a `ContainerEntry`, so the type survives
the expansion.

Typical usage example:

    entries = parse_containers_list(yaml_fast.safe_load(text)["containers_list"])
"""

import functools
from collections.abc import Mapping
from typing import TYPE_CHECKING, Annotated, Any, Literal, Optional

import yaml
from yaml.representer import SafeRepresenter

if TYPE_CHECKING:
    import pydantic

# The tiers an entry's `tier` may name, each with the PriorityClass its pods run at. One tier
# maps to exactly one class, which is why the house's services split in two: the edge and SSO
# run at homelab-critical, the automation chain one band below it. `platform` is critical
# without being home-critical (the registry, the UPS primary). A misspelt tier would silently
# drop the entry out of every set `renderer/template_filters/service_tier.py` derives, so the
# parse refuses an unknown value rather than reading it as untiered.
SERVICE_TIERS = {
    "home-edge": "homelab-critical",
    "home-automation": "homelab-automation",
    "platform": "homelab-critical",
}


def _known_tier(tier: str | None) -> str | None:
    if tier is not None and tier not in SERVICE_TIERS:
        raise ValueError(f"unknown tier {tier!r}")
    return tier


@functools.cache
def service_model() -> "type[pydantic.BaseModel]":
    """The model that names every key an entry may carry.

    Built at the first parse, because pydantic takes most of a short command's start time and
    many of the importers parse no entry.
    """
    import pydantic

    name = Annotated[str, pydantic.StringConstraints(min_length=1)]
    tier = Annotated[str | None, pydantic.AfterValidator(_known_tier)]
    strings = list[str] | None
    mappings = list[dict[str, Any]] | None
    strict = pydantic.ConfigDict(extra="forbid", strict=True)

    # What Claude's Authelia accounts may do on a gated entry's LAN name.
    # `k8s/roles/authelia/builder_lib/claude_rules.py:claude_rules` renders it.
    claude_access = pydantic.create_model(
        "ClaudeAccess",
        __config__=strict,
        level=(
            Literal["closed", "tests_only", "operator_sessions", "read_only"],
            ...,
        ),
        post_reads=(strings, None),
    )

    # The keys an entry may carry, as `pydantic.create_model` fields: (type, default).
    fields: dict[str, Any] = {
        "name": (name, ...),
        "tier": (tier, None),
        "depends_on": (strings, None),
        "port": (int | None, None),
        "udp_port": (int | None, None),
        "service_port_name": (str | None, None),
        "service_extra_ports": (mappings, None),
        "host_backed": (bool | None, None),
        "hostname": (str | None, None),
        "extra_hostnames": (strings, None),
        "public_route": (bool | None, None),
        "auth_exempt": (Optional[name], None),
        "api_only": (Optional[name], None),
        "auth_tier": (str | None, None),
        "claude_access": (claude_access | None, None),
        "bridge_bypass_prefixes": (strings, None),
        "bridge_bypass_local": (bool | None, None),
        "probe": (bool | None, None),
        "metrics": (mappings, None),
        "homepage_widget": (bool | None, None),
        "netpol_from": (strings, None),
        "netpol_fences": (mappings, None),
        "netpol_role_owned": (bool | None, None),
        "backup_claims": (strings, None),
        "no_backup_claims": (dict[str, name] | None, None),
        "r2_backup_claims": (strings, None),
        "weekly_backup_claims": (dict[str, int] | None, None),
    }

    return pydantic.create_model("ServiceEntry", __config__=strict, **fields)


class ContainerEntryError(ValueError):
    """A `containers_list` entry that no reader can use."""


class ContainerEntry(dict):
    """One `containers_list` entry: a mapping with a non-empty `name` and a known `tier`.

    Only `parse_containers_list` builds one from YAML. `name` is the only attribute: it never
    collides with a key a template reads differently, because every entry carries the key.
    """

    @property
    def name(self) -> str:
        return self["name"]


def gated(entry: Mapping[str, Any]) -> bool:
    """Whether the entry's route sits behind Authelia's forward-auth middleware.

    A routed entry, one with a `hostname`, is gated unless it carries `auth_exempt`, the
    reason it serves without the gate.
    """
    # DECIDED: a routed entry is gated unless it records why not. (ADR-0045)
    return bool(entry.get("hostname")) and "auth_exempt" not in entry


# SafeDumper refuses a dict subclass it has no representer for; `json` needs no such entry.
for _dumper in (yaml.SafeDumper, getattr(yaml, "CSafeDumper", None)):
    if _dumper is not None:
        _dumper.add_representer(ContainerEntry, SafeRepresenter.represent_dict)


def parse_containers_list(raw: object) -> tuple[ContainerEntry, ...]:
    """`raw`'s entries as `ContainerEntry` values, in list order. A null list reads as empty.

    Args:
        raw: The list as YAML loaded it.

    Raises:
        ContainerEntryError: `raw` is not a list, or an entry is not a mapping, has no
            non-empty string `name`, repeats another entry's `name`, declares a `tier`
            outside `SERVICE_TIERS`, carries a key `service_model` does not name, or gives a key
            a value of the wrong type.
    """
    import pydantic

    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise ContainerEntryError(
            f"containers_list must be a list, got {type(raw).__name__}"
        )
    entries: list[ContainerEntry] = []
    seen: set[str] = set()
    for position, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ContainerEntryError(
                f"containers_list item {position} must be a mapping, got {item!r}"
            )
        try:
            service_model().model_validate(item)
        except pydantic.ValidationError as exc:
            raise ContainerEntryError(_refusal(position, item, exc)) from exc
        name = item["name"]
        if name in seen:
            raise ContainerEntryError(
                f"containers_list names {name!r} twice; a lookup by name would read the first"
            )
        seen.add(name)
        entries.append(ContainerEntry(item))
    return tuple(entries)


def _refusal(position: int, item: dict, exc: "pydantic.ValidationError") -> str:
    """The message for `item`'s first validation error, naming the entry and the key."""
    error = exc.errors()[0]
    field = str(error["loc"][0])
    if field == "name":
        return f"containers_list item {position} has no `name`: {item!r}"
    name = item["name"]
    if field == "tier":
        return (
            f"containers_list entry {name!r} declares unknown tier {item['tier']!r}; "
            f"known: {', '.join(SERVICE_TIERS)}"
        )
    if error["type"] == "extra_forbidden":
        return f"containers_list entry {name!r} has unknown key {field!r}"
    return f"containers_list entry {name!r} key {field!r}: {error['msg']}"
