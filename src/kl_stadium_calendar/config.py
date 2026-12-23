from __future__ import annotations

import json
from pathlib import Path

from .models import SourceConfig, SourceMethod

VENUE_ALIAS_GROUPS: dict[str, tuple[str, ...]] = {
    "Bukit Jalil National Stadium": (
        "Bukit Jalil National Stadium",
        "National Stadium Bukit Jalil",
        "Stadium Nasional Bukit Jalil",
        "TM National Stadium",
        "TM Stadium Nasional",
        "Stadium Nasional",
    ),
    "Unifi Arena": (
        "Unifi Arena",
        "Axiata Arena",
        "Putra Indoor Stadium",
        "Putra Stadium",
        "Stadium Putra",
    ),
    "National Hockey Stadium": (
        "National Hockey Stadium",
        "National Hockey Stadium Bukit Jalil",
        "Stadium Hoki Nasional",
        "Stadium Hoki Nasional Bukit Jalil",
    ),
}

DEFAULT_VENUE_ALIASES = tuple(
    alias for aliases in VENUE_ALIAS_GROUPS.values() for alias in aliases
)


def load_sources(path: Path) -> list[SourceConfig]:
    raw_sources = json.loads(path.read_text(encoding="utf-8"))
    sources: list[SourceConfig] = []
    for item in raw_sources:
        allowed = tuple(SourceMethod(method) for method in item.get("allowed_methods", []))
        aliases = tuple(item.get("venue_aliases") or DEFAULT_VENUE_ALIASES)
        sources.append(
            SourceConfig(
                id=item["id"],
                name=item["name"],
                url=item["url"],
                priority=int(item.get("priority", 50)),
                allowed_methods=allowed,
                venue_aliases=aliases,
                enabled=bool(item.get("enabled", True)),
                note=item.get("note"),
                request_json=item.get("request_json"),
                request_pages=int(item.get("request_pages", 1)),
                follow_links=item.get("follow_links"),
                max_pages=int(item.get("max_pages", 80)),
                min_events=int(item.get("min_events", 0)),
            )
        )
    return sources


def load_blocklist(path: Path) -> tuple[str, ...]:
    """URL substrings of known false-positive events. Missing file means no blocks."""
    if not path.exists():
        return ()
    items = json.loads(path.read_text(encoding="utf-8"))
    return tuple(item["match"] for item in items if item.get("match"))


def load_small_event_filter(path: Path) -> tuple[frozenset[str], tuple[str, ...]]:
    """Source ids and title keywords marking small community sessions to hide."""
    if not path.exists():
        return frozenset(), ()
    data = json.loads(path.read_text(encoding="utf-8"))
    return frozenset(data.get("source_ids", [])), tuple(data.get("keywords", []))
