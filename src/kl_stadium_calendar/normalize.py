from __future__ import annotations

import hashlib
import re
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from .config import DEFAULT_VENUE_ALIASES, VENUE_ALIAS_GROUPS
from .models import Event, RawEvent, SourceConfig

MALAYSIA_TZ = ZoneInfo("Asia/Kuala_Lumpur")

STABLE_ID_VENUE_NAMES = {
    "Unifi Arena": "Axiata Arena",
}


def normalize_events(
    raw_events: list[RawEvent],
    sources: dict[str, SourceConfig],
    now: datetime | None = None,
    blocked: tuple[str, ...] = (),
    small_filter: tuple[frozenset[str], tuple[str, ...]] = (frozenset(), ()),
    dropped_small: list[str] | None = None,
) -> list[Event]:
    cutoff = now or datetime.now(MALAYSIA_TZ)
    normalized: list[Event] = []
    for raw in raw_events:
        if _excluded_event(raw, blocked):
            continue
        if raw.start is None:
            continue
        start = _localize(raw.start)
        end = _localize(raw.end) if raw.end else None
        if end is not None and (end <= start or _is_placeholder_end(start, end)):
            end = None
        if _has_passed(start, end, cutoff):
            continue
        source = sources[raw.source_id]
        venue = _resolve_venue(raw.venue, source.venue_aliases)
        if venue is None:
            continue
        if _is_small_event(raw, small_filter):
            if dropped_small is not None:
                dropped_small.append(f"{start.date().isoformat()} {raw.title}")
            continue
        event_id = _stable_id(raw.title, start, _stable_id_venue(venue))
        normalized.append(
            Event(
                id=event_id,
                title=_clean_title(raw.title),
                start=start,
                end=end,
                venue=venue,
                address=raw.address,
                url=_clean_url(raw.url or raw.source_url),
                category=raw.category,
                description=raw.description,
                status=raw.status,
                confidence=max(1, 100 - source.priority),
                sources=[
                    {
                        "id": raw.source_id,
                        "name": raw.source_name,
                        "url": raw.source_url,
                        "method": raw.method.value,
                    }
                ],
            )
        )
    return normalized


def _is_placeholder_end(start: datetime, end: datetime) -> bool:
    """Same-day 23:59 end, which ticketing sites (e.g. Fantopia) use for 'no end time given'."""
    return end.date() == start.date() and (end.hour, end.minute) == (23, 59)


def _has_passed(start: datetime, end: datetime | None, cutoff: datetime) -> bool:
    """Keep events on the run's own day and multi-day events still running.

    The daily run happens in the early morning, so comparing start to the run time
    dropped date-only (midnight) listings on the morning of the event.
    """
    if start.date() >= cutoff.date():
        return False
    return end is None or end < cutoff


def _clean_title(title: str) -> str:
    """Drop a trailing '@ <known venue>' suffix, e.g. Songkick's 'Artist @ Unifi Arena'."""
    head, sep, tail = title.rpartition(" @ ")
    if sep and head and any(
        _norm(alias) in _norm(tail)
        for aliases in VENUE_ALIAS_GROUPS.values()
        for alias in aliases
    ):
        return head.strip()
    return title


def _clean_url(url: str | None) -> str | None:
    if not url or "utm_" not in url:
        return url
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.startswith("utm_")]
    return urlunsplit(parts._replace(query=urlencode(query)))


def _localize(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=MALAYSIA_TZ)
    return value.astimezone(MALAYSIA_TZ)


def _excluded_event(raw: RawEvent, blocked: tuple[str, ...]) -> bool:
    urls = (raw.url, raw.source_url)
    return any(
        part in url
        for url in urls
        if url
        for part in blocked
    )


def _is_small_event(raw: RawEvent, small_filter: tuple[frozenset[str], tuple[str, ...]]) -> bool:
    source_ids, keywords = small_filter
    if raw.source_id not in source_ids or not keywords:
        return False
    pattern = r"\b(?:" + "|".join(re.escape(word) for word in keywords) + r")\b"
    return re.search(pattern, raw.title, re.IGNORECASE) is not None


def _resolve_venue(venue: str | None, source_aliases: tuple[str, ...]) -> str | None:
    if not venue:
        return None
    aliases = source_aliases or DEFAULT_VENUE_ALIASES
    allowed_aliases = {_norm(alias) for alias in aliases}
    normalized_venue = _norm(venue)
    for canonical, canonical_aliases in VENUE_ALIAS_GROUPS.items():
        for alias in canonical_aliases:
            normalized_alias = _norm(alias)
            if normalized_alias not in allowed_aliases:
                continue
            if normalized_alias in normalized_venue or normalized_venue in normalized_alias:
                return canonical
    return None


def dedupe_key(event: Event) -> tuple[str, str, str]:
    return (event.start.date().isoformat(), _norm(event.venue), _title_fingerprint(event.title))


def _stable_id(title: str, start: datetime, venue: str) -> str:
    key = f"{start.date().isoformat()}|{_norm(venue)}|{_title_fingerprint(title)}"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return f"{digest}@kl-stadium-calendar"


def _stable_id_venue(venue: str) -> str:
    return STABLE_ID_VENUE_NAMES.get(venue, venue)


def _title_fingerprint(title: str) -> str:
    stopwords = {"world", "tour", "live", "concert", "malaysia", "kuala", "lumpur"}
    words = [word for word in re.findall(r"[a-z0-9]+", title.lower()) if word not in stopwords]
    return " ".join(words[:8]) or _norm(title)


def _norm(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.lower()))
