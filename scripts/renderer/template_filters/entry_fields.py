"""Filters returning the values a template collects from every `containers_list` entry.

A template that loops `containers_list` itself may read any field of any entry (#4395). Each
filter here returns only the values its template renders, never an entry.
"""

from collections.abc import Mapping, Sequence
from typing import Any


def entry_names(containers_list: Sequence[Mapping[str, Any]] | None) -> list[str]:
    """Each entry's `name`, in list order."""
    return [entry["name"] for entry in containers_list or []]


def lan_hostnames(containers_list: Sequence[Mapping[str, Any]] | None) -> list[str]:
    """The names an entry's routes answer on, in list order: `hostname`, then `extra_hostnames`.

    An entry contributes its `hostname` when it sets one and its `extra_hostnames` either way.
    The names are bare: the template appends `.local.<domain>`.
    """
    names: list[str] = []
    for entry in containers_list or []:
        if "hostname" in entry:
            names.append(entry["hostname"])
        names.extend(entry.get("extra_hostnames", []))
    return names
