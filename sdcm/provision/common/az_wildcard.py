# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
#
# See LICENSE for more details.
#
# Copyright (c) 2026 ScyllaDB

"""The `*` entry of `availability_zone`: one zone, chosen by the backend.

`'*'` asks for one zone, `'*,*,*'` for three distinct zones, `'a,*'` keeps `a` and leaves the second slot to
the backend. The entry count still sets `racks_count`, so a wildcard changes which zones are used, never how
many.
"""

AZ_WILDCARD = "*"


def split_az(value: str | None) -> list[str]:
    """The comma-separated entries of an `availability_zone` value, wildcards included."""
    return [entry.strip() for entry in (value or "").split(",") if entry.strip()]


def has_az_wildcard(value: str | None) -> bool:
    """True when `value` has at least one `*` entry."""
    return AZ_WILDCARD in split_az(value)


def named_az_letters(value: str | None) -> list[str]:
    """The entries of `value` that name a zone, i.e. all but the wildcards."""
    return [entry for entry in split_az(value) if entry != AZ_WILDCARD]


def fill_az_slots(configured: list[str], candidates: list[str]) -> list[str]:
    """Fill the zone slots of `configured` from `candidates`, best first.

    Named entries that are candidates keep their place at the front. Every other slot - a wildcard, or a named
    zone that is not a candidate - takes the next candidate not used yet, so the result holds distinct zones.
    The result is shorter than `configured` when there are too few candidates; callers decide whether that is
    an error.
    """
    resolved = [letter for letter in configured if letter in candidates]
    resolved += [letter for letter in candidates if letter not in resolved][: len(configured) - len(resolved)]
    return resolved


# Each backend's own default: Azure with no zone (Azure places the VMs), OCI in AD-1, which every region has.
_SINGLE_ZONE_WILDCARD = {"azure": "", "oci": "a"}


def resolve_backend_az_wildcards(params) -> None:
    """Resolve a lone `*` for Azure and OCI to that backend's default placement.

    Their provisioners place a whole region in one zone, so config validation allows only one zone there. AWS
    and GCE resolve wildcards in `AZResolver` and `GceAZResolver`.
    """
    backend = params.get("cluster_backend")
    if backend in _SINGLE_ZONE_WILDCARD and has_az_wildcard(params.get("availability_zone")):
        params["availability_zone"] = _SINGLE_ZONE_WILDCARD[backend]
