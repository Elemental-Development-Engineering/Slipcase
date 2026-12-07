"""Holding placement, locations and digital providers (domain-model §4.3; INV-04, INV-06, INV-13).

Pure. Location rules work on a ``{location_id: parent_id}`` map of the whole tree (a household
has tens of shelves, so the service loads it inside the write transaction and the walk sees the
committed state).

* INV-04: a ``PHYSICAL`` Holding has no ``digital_provider_id``; an ``OWNED_FILE`` or
  ``STOREFRONT_ENTITLEMENT`` has no ``location_id``. Both are optional within their kind. A
  PATCH that changes ``ownership_kind`` is valid exactly when the resulting row satisfies
  INV-04/05/06 (the M1 code ``ownership_kind_requires_place_change`` is retired in M2).
* INV-06: ``condition`` only on ``PHYSICAL``.
* INV-13: no cycles, never its own parent, depth ≤ :data:`MAX_LOCATION_DEPTH` (a root has depth
  1), sibling names unique case-insensitively.
* Providers: label unique case-insensitively; ``website_url`` is ``http(s)://`` and ≤500.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Final
from urllib.parse import urlsplit

from accession.errors import FieldError

__all__ = [
    "MAX_LOCATION_DEPTH",
    "location_ancestors",
    "location_depth",
    "location_descendants",
    "location_name_errors",
    "location_parent_errors",
    "location_path",
    "location_subtree_height",
    "name_key",
    "placement_errors",
    "provider_label_errors",
    "website_url_errors",
]

MAX_LOCATION_DEPTH: Final = 8

Parents = Mapping[str, str | None]


def name_key(name: str) -> str:
    """Case-insensitive comparison key for sibling location names and provider labels.

    ``casefold`` is at least as strict as SQLite's ASCII ``NOCASE`` collation used by the
    unique indexes, so the service rejects every name the index would reject (and a few
    non-ASCII case variants the index would let through).
    """
    return name.strip().casefold()


# --------------------------------------------------------------------------- holdings


def placement_errors(
    ownership_kind: str,
    location_id: str | None,
    digital_provider_id: str | None,
    condition: str | None = None,
    loc: tuple[str | int, ...] = ("body",),
) -> list[FieldError]:
    """INV-04 and the ``condition`` half of INV-06 for the resulting Holding row."""
    errors: list[FieldError] = []
    if ownership_kind == "PHYSICAL" and digital_provider_id is not None:
        errors.append(
            FieldError(
                (*loc, "digital_provider_id"),
                "digital_provider_requires_digital_kind",
                "A physical copy has a location, not a digital provider.",
            )
        )
    if ownership_kind != "PHYSICAL" and location_id is not None:
        errors.append(
            FieldError(
                (*loc, "location_id"),
                "location_requires_physical",
                "Only a physical copy has a shelf location; use digital_provider_id instead.",
            )
        )
    if ownership_kind != "PHYSICAL" and condition is not None:
        errors.append(
            FieldError(
                (*loc, "condition"),
                "condition_requires_physical",
                "Condition applies only to physical copies.",
            )
        )
    return errors


# --------------------------------------------------------------------------- locations


def location_ancestors(parents: Parents, location_id: str) -> list[str]:
    """Ancestors of ``location_id``, nearest first (stops at a root or at a corrupt cycle)."""
    out: list[str] = []
    seen = {location_id}
    current = parents.get(location_id)
    while current is not None and current not in seen:
        out.append(current)
        seen.add(current)
        current = parents.get(current)
    return out


def location_depth(parents: Parents, location_id: str) -> int:
    """1 for a root, 2 for its child, ..."""
    return len(location_ancestors(parents, location_id)) + 1


def _children(parents: Parents) -> dict[str, list[str]]:
    children: dict[str, list[str]] = {}
    for child, parent in parents.items():
        if parent is not None:
            children.setdefault(parent, []).append(child)
    return children


def location_descendants(parents: Parents, location_id: str) -> set[str]:
    """``location_id`` and every location below it (the search ``location_id`` filter)."""
    children = _children(parents)
    out = {location_id}
    stack = [location_id]
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in out:
                out.add(child)
                stack.append(child)
    return out


def location_subtree_height(parents: Parents, location_id: str) -> int:
    """Levels in the subtree rooted at ``location_id`` (1 for a leaf)."""
    children = _children(parents)
    height = 0
    level = [location_id]
    seen: set[str] = set()
    while level:
        height += 1
        seen.update(level)
        level = [c for n in level for c in children.get(n, []) if c not in seen]
    return height


def location_path(parents: Parents, names: Mapping[str, str], location_id: str) -> list[str]:
    """Names from the root down to ``location_id`` inclusive (``["Office", "Bookcase 1"]``)."""
    chain = [location_id, *location_ancestors(parents, location_id)]
    return [names[i] for i in reversed(chain)]


def location_parent_errors(
    parents: Parents,
    location_id: str | None,
    parent_id: str | None,
    loc: tuple[str | int, ...] = ("body", "parent_id"),
) -> list[FieldError]:
    """INV-13 for creating (``location_id`` None) or re-parenting a location.

    ``parents`` is the stored tree; an unknown ``parent_id`` is a ``404`` the caller raises
    before this check.
    """
    if parent_id is None:
        return []
    if location_id is not None and parent_id == location_id:
        return [FieldError(loc, "location_self_parent", "A location cannot be its own parent.")]
    if location_id is not None and location_id in location_ancestors(parents, parent_id):
        return [
            FieldError(
                loc, "location_cycle", "That parent is inside this location; pick another one."
            )
        ]
    height = location_subtree_height(parents, location_id) if location_id is not None else 1
    if location_depth(parents, parent_id) + height > MAX_LOCATION_DEPTH:
        return [
            FieldError(
                loc,
                "location_depth_exceeded",
                f"Locations nest at most {MAX_LOCATION_DEPTH} levels deep.",
            )
        ]
    return []


def location_name_errors(
    name: str,
    sibling_names: Iterable[str],
    loc: tuple[str | int, ...] = ("body", "name"),
) -> list[FieldError]:
    """INV-13 sibling uniqueness. ``sibling_names`` excludes the location being edited."""
    key = name_key(name)
    if any(name_key(other) == key for other in sibling_names):
        return [
            FieldError(
                loc,
                "location_name_taken",
                "Another location with this name already exists in the same place.",
            )
        ]
    return []


# --------------------------------------------------------------------------- providers

_HOST = re.compile(r"^[A-Za-z0-9.\-\[\]:]+$")


def website_url_errors(
    url: str | None, loc: tuple[str | int, ...] = ("body", "website_url")
) -> list[FieldError]:
    """``http(s)://host[...]``, ≤500 characters, no credentials, no whitespace."""
    if url is None:
        return []
    bad = [FieldError(loc, "invalid_website_url", "Use an http:// or https:// web address.")]
    if len(url) > 500 or any(c.isspace() for c in url):
        return bad
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        return bad
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return bad
    if parts.username is not None or parts.password is not None:
        return bad
    if not _HOST.fullmatch(parts.netloc):
        return bad
    return []


def provider_label_errors(
    label: str,
    other_labels: Iterable[str],
    loc: tuple[str | int, ...] = ("body", "label"),
) -> list[FieldError]:
    key = name_key(label)
    if any(name_key(other) == key for other in other_labels):
        return [
            FieldError(loc, "provider_label_taken", "A digital provider with this label exists.")
        ]
    return []
