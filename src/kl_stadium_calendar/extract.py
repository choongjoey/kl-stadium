from __future__ import annotations

import json
import re
from html import unescape
from datetime import datetime, time, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urljoin
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, Tag
from dateutil.parser import parse as parse_datetime
from icalendar import Calendar

from .models import DiscoveredSource, RawEvent, SourceMethod


def extract_events(discovered: DiscoveredSource) -> list[RawEvent]:
    match discovered.method:
        case SourceMethod.ICS:
            return _extract_ics(discovered)
        case SourceMethod.RSS | SourceMethod.ATOM:
            return _extract_feed(discovered)
        case SourceMethod.API_JSON:
            return _extract_api_json(discovered)
        case SourceMethod.JSON_LD:
            return _extract_json_ld(discovered)
        case SourceMethod.HTML:
            return _extract_html(discovered)
    return []


def _base_event(discovered: DiscoveredSource, title: str) -> RawEvent:
    return RawEvent(
        title=_clean(unescape(title)),
        source_id=discovered.config.id,
        source_name=discovered.config.name,
        source_url=discovered.url,
        method=discovered.method,
    )


def _extract_ics(discovered: DiscoveredSource) -> list[RawEvent]:
    calendar = Calendar.from_ical(discovered.fetched.text)
    events: list[RawEvent] = []
    for component in calendar.walk("VEVENT"):
        summary = str(component.get("summary", "")).strip()
        if not summary:
            continue
        event = _base_event(discovered, summary)
        event.start = _ical_datetime(component.decoded("dtstart", None))
        event.end = _ical_datetime(component.decoded("dtend", None))
        event.venue = _optional_str(component.get("location"))
        event.description = _optional_str(component.get("description"))
        event.url = _optional_str(component.get("url"))
        events.append(event)
    return events


def _extract_feed(discovered: DiscoveredSource) -> list[RawEvent]:
    root = ElementTree.fromstring(discovered.fetched.text.encode("utf-8"))
    items = root.findall(".//item") or root.findall("{http://www.w3.org/2005/Atom}entry")
    events: list[RawEvent] = []
    for item in items:
        title = _find_text(item, "title")
        if not title:
            continue
        event = _base_event(discovered, title)
        event.url = _find_text(item, "link") or item.findtext("{http://www.w3.org/2005/Atom}link")
        event.description = _find_text(item, "description") or _find_text(item, "summary")
        event.start = _parse_first_date(
            _find_text(item, "startDate"),
            _find_text(item, "eventDate"),
            _find_text(item, "pubDate"),
            _find_text(item, "published"),
            _find_text(item, "updated"),
        )
        event.venue = _find_text(item, "location") or _find_text(item, "venue")
        events.append(event)
    return events


def _extract_api_json(discovered: DiscoveredSource) -> list[RawEvent]:
    payload = json.loads(discovered.fetched.text)
    if isinstance(payload, dict) and isinstance(payload.get("documents"), list) and (
        "livenation." in discovered.url
    ):
        return _extract_livenation_search_api(discovered, payload["documents"])
    candidates = _event_candidates(payload)
    return [
        _event_from_mapping(discovered, candidate)
        for candidate in candidates
        if _event_title(candidate)
    ]


def _extract_json_ld(discovered: DiscoveredSource) -> list[RawEvent]:
    soup = BeautifulSoup(discovered.fetched.text, "html.parser")
    events: list[RawEvent] = []
    for script in soup.find_all("script", {"type": "application/ld+json"}):
        if not script.string:
            continue
        try:
            payload = json.loads(script.string)
        except json.JSONDecodeError:
            continue
        for candidate in _event_candidates(payload):
            if _event_title(candidate):
                events.append(_event_from_mapping(discovered, candidate))
    return events


def _extract_html(discovered: DiscoveredSource) -> list[RawEvent]:
    if "livenation.my/event/" in discovered.url:
        events = _extract_livenation_event_page(discovered)
        if events:
            return events

    if "livenation.my" in discovered.url and "tickets-vdp" in discovered.url:
        events = _extract_livenation_venue_page(discovered)
        if events:
            return events

    if "starplanet.com.my/show/" in discovered.url:
        events = _extract_starplanet_show_page(discovered)
        if events:
            return events

    if "hellouniverse.asia" in discovered.url:
        events = _extract_hello_universe_home(discovered)
        if events:
            return events

    if "ilassotickets.com" in discovered.url:
        events = _extract_ilasso_default(discovered)
        if events:
            return events

    if "concertarchives.org/venues/" in discovered.url:
        events = _extract_concert_archives_venue(discovered)
        if events:
            return events

    if "ticket2u.com.my/event/" in discovered.url:
        events = _extract_ticket2u_event_page(discovered)
        if events:
            return events

    json_ld_source = DiscoveredSource(
        discovered.config,
        SourceMethod.JSON_LD,
        discovered.url,
        discovered.reason,
        discovered.fetched,
    )
    events = _extract_json_ld(json_ld_source)
    for event in events:
        event.method = SourceMethod.HTML
    return events


LIVENATION_MAX_RUN_DAYS = 7


def _extract_livenation_search_api(
    discovered: DiscoveredSource, documents: list[Any]
) -> list[RawEvent]:
    """Live Nation's public /__api/search/events listing.

    A multi-night run is one record (eventDateUtc..eventDateToUtc); emit one event per night.
    A 23:59 local start with no showTime is Live Nation's "time TBA" placeholder: emit a
    date-only (all-day) event so a source with a real time can fill it in during dedupe.
    """
    events: list[RawEvent] = []
    for doc in documents:
        if not isinstance(doc, dict) or doc.get("isDeleted") or not doc.get("name"):
            continue
        first = _parse_first_date(_nested(doc, "eventDateUtc"))
        if first is None:
            continue
        last = _parse_first_date(_nested(doc, "eventDateToUtc")) or first
        try:
            tz = ZoneInfo(_nested(doc, "ianaTimeZone") or "Asia/Kuala_Lumpur")
        except (KeyError, ValueError):
            tz = ZoneInfo("Asia/Kuala_Lumpur")
        first, last = first.astimezone(tz), last.astimezone(tz)
        time_tba = not _nested(doc, "showTime") and (first.hour, first.minute) == (23, 59)
        days = (last.date() - first.date()).days
        nights = [first.date() + timedelta(days=n) for n in range(days + 1)]
        if days > LIVENATION_MAX_RUN_DAYS:
            nights = [first.date()]

        venue = doc.get("venue") if isinstance(doc.get("venue"), dict) else {}
        genres = [g.get("name") for g in doc.get("genres") or [] if isinstance(g, dict)]
        for night in nights:
            event = _base_event(discovered, str(doc["name"]))
            if time_tba:
                event.start = datetime.combine(night, time(0, 0), tz)
                event.end = event.start + timedelta(days=1)
            else:
                event.start = datetime.combine(night, first.timetz())
            event.venue = _nested(venue, "name")
            event.address = _nested(venue, "address")
            event.url = urljoin("https://www.livenation.my/", _nested(doc, "url") or "")
            event.category = ", ".join(g for g in genres if g) or "Concert"
            event.description = f"{event.title} at {event.venue}" if event.venue else None
            event.raw = doc
            events.append(event)
    return events


def _extract_livenation_event_page(discovered: DiscoveredSource) -> list[RawEvent]:
    soup = BeautifulSoup(discovered.fetched.text, "html.parser")
    lines = _text_lines(soup)
    title = _clean(_first_heading(soup) or "")
    if not title:
        return []

    date_index = _line_index(lines, "Show Date:")
    date_value = _line_after_label(lines, "Show Date:") or _next_matching_line(
        lines, 0, r"\d{1,2}\s+\w+\s+\d{4}"
    )
    time_value = _time_from_line(
        _next_matching_line(
            lines,
            (date_index + 2) if date_index is not None else 0,
            r"\d{1,2}:\d{2}\s*(am|pm|AM|PM)",
        )
    )
    venue = _line_after_label(lines, "Venue Name:")
    address = _line_after_label(lines, "Venue Address:")
    if not date_value or not venue:
        return []

    event = _base_event(discovered, title)
    event.start = _parse_first_date(_join_date_time(_strip_weekday(date_value), time_value))
    event.venue = venue
    event.address = address
    event.url = discovered.url
    event.category = "Concert"
    event.description = f"{title} at {venue}"
    return [event]


def _extract_livenation_venue_page(discovered: DiscoveredSource) -> list[RawEvent]:
    soup = BeautifulSoup(discovered.fetched.text, "html.parser")
    text_lines = _text_lines(soup)
    event_links = [
        urljoin(discovered.url, link.get("href"))
        for link in soup.find_all("a", href=True)
        if str(link.get("href")).startswith("/event/")
        and str(link.get("href")) not in {"/event/allevents"}
    ]

    events: list[RawEvent] = []
    link_index = 0
    for index, line in enumerate(text_lines):
        if line != "Find Tickets" or index == 0:
            continue
        title = _previous_livenation_title(text_lines, index)
        if not title:
            continue
        date_value = _next_matching_line(text_lines, index + 1, r"\d{1,2}\s+\w+\s+\d{4}")
        if not date_value:
            continue
        time_value = _next_livenation_time_line(text_lines, index + 1)
        event = _base_event(discovered, title)
        event.start = _parse_first_date(_join_date_time(_strip_weekday(date_value), time_value))
        event.venue = (
            discovered.config.venue_aliases[0]
            if discovered.config.venue_aliases
            else "Unifi Arena"
        )
        event.address = "217, Bukit Jalil, 57000 Kuala Lumpur, Malaysia"
        event.url = event_links[link_index] if link_index < len(event_links) else discovered.url
        event.category = "Concert"
        event.description = f"{title} at {event.venue}"
        events.append(event)
        link_index += 1
    return events


def _extract_starplanet_show_page(discovered: DiscoveredSource) -> list[RawEvent]:
    soup = BeautifulSoup(discovered.fetched.text, "html.parser")
    lines = _text_lines(soup)
    title = _strip_starplanet_date_prefix(_first_heading(soup) or "")
    date_pattern = r"\d{1,2}\s+\w+\s+\d{4},.*\d{1,2}:\d{2}\s*(am|pm)"
    date_index, _ = _first_line_match(lines, date_pattern)
    if not title or date_index is None:
        return []

    # Multi-night runs list one date per line, directly above the venue.
    dates: list[str] = []
    for line in lines[date_index:]:
        if not re.search(date_pattern, line, re.IGNORECASE):
            break
        dates.append(line)

    venue = _next_venue_like_line(lines, date_index + len(dates))
    if not venue:
        return []

    events: list[RawEvent] = []
    for date_value in dates:
        event = _base_event(discovered, title)
        event.start = _parse_first_date(date_value.replace(",", ""))
        event.venue = venue
        event.url = discovered.url
        event.category = "Concert"
        event.description = f"{title} at {venue}"
        events.append(event)
    return events


def _extract_hello_universe_home(discovered: DiscoveredSource) -> list[RawEvent]:
    soup = BeautifulSoup(discovered.fetched.text, "html.parser")
    lines = _section_lines(_text_lines(soup), "Upcoming Events", "Who We Are")
    events: list[RawEvent] = []
    month_names = {
        "Jan",
        "Feb",
        "Mar",
        "Apr",
        "May",
        "Jun",
        "Jul",
        "Aug",
        "Sep",
        "Oct",
        "Nov",
        "Dec",
    }
    for index, line in enumerate(lines[:-1]):
        if line not in month_names or not re.fullmatch(r"\d{1,2}", lines[index + 1]):
            continue
        next_index = _next_month_day_index(lines, index + 2, month_names) or len(lines)
        block = lines[index + 2 : next_index]
        time_index = _first_index(block, r"\d{1,2}:\d{2}\s*(AM|PM|am|pm)")
        if time_index is None or time_index < 2 or time_index + 1 >= len(block):
            continue

        artist = block[time_index - 2]
        subtitle = block[time_index - 1]
        year_match = re.search(r"\b(20\d{2})\b", subtitle)
        if not year_match:
            continue

        title = f"{artist} {subtitle}"
        venue = block[time_index + 1]
        event = _base_event(discovered, title)
        date_time = f"{line} {lines[index + 1]} {year_match.group(1)} {block[time_index]}"
        event.start = _parse_first_date(date_time)
        event.venue = venue
        event.url = discovered.url
        event.category = "Concert"
        if time_index + 2 < len(block):
            event.description = block[time_index + 2]
        events.append(event)
    return events


def _extract_concert_archives_venue(discovered: DiscoveredSource) -> list[RawEvent]:
    soup = BeautifulSoup(discovered.fetched.text, "html.parser")
    table = soup.find("table", {"id": "band-show-table-condensed"})
    if table is None:
        return []

    events: list[RawEvent] = []
    for row in table.find_all("tr"):
        cells = row.find_all("td")
        if len(cells) < 4:
            continue
        date_span = cells[0].find("span")
        date_value = _clean(
            date_span.get_text(" ", strip=True)
            if date_span
            else cells[0].get_text(" ", strip=True)
        )
        if not date_value or "Cancelled" in date_value:
            continue
        artist_node = cells[1].find("strong")
        artist = _clean(artist_node.get_text(" ", strip=True) if artist_node else "")
        tour_node = cells[1].find("p", class_="tour-title")
        tour = _clean(tour_node.get_text(" ", strip=True) if tour_node else "")
        title = _join_artist_tour(artist, tour)
        venue = _clean(cells[2].get_text(" ", strip=True))
        location = _clean(cells[3].get_text(" ", strip=True))
        if not title or not venue:
            continue

        event = _base_event(discovered, title)
        event.start = _parse_first_date(date_value)
        event.venue = venue
        event.address = location
        link = cells[1].find("a", href=True)
        event.url = urljoin(discovered.url, link["href"]) if link else discovered.url
        event.category = "Concert"
        event.description = f"{title} at {venue}"
        events.append(event)
    return events


def _extract_ilasso_default(discovered: DiscoveredSource) -> list[RawEvent]:
    soup = BeautifulSoup(discovered.fetched.text, "html.parser")
    events: list[RawEvent] = []
    for heading in soup.find_all("h5"):
        link = heading.find("a", href=True)
        title = _clean(heading.get_text(" ", strip=True))
        if not title or not link:
            continue
        event_url = urljoin(discovered.url, link["href"])
        siblings = []
        for sibling in heading.next_siblings:
            text = sibling.get_text(" ", strip=True) if isinstance(sibling, Tag) else str(sibling).strip()
            if text:
                siblings.append(text)
            if len(siblings) >= 3:
                break
        venue = siblings[0] if siblings else None
        date_str = next((s for s in siblings[1:] if re.search(r"\d", s)), None)
        event = _base_event(discovered, title)
        event.start = _parse_first_date(date_str)
        event.venue = venue
        event.url = event_url
        event.category = "Concert"
        events.append(event)
    return events


def _extract_ticket2u_event_page(discovered: DiscoveredSource) -> list[RawEvent]:
    soup = BeautifulSoup(discovered.fetched.text, "html.parser")
    lines = [
        line
        for line in _text_lines(soup)
        if not line.startswith("{{$t(") and line not in {"Map", "Waze", "Google Maps"}
    ]
    title = _clean((soup.title.string if soup.title else "").split("|")[0])
    if not title:
        title = _first_non_nav_line(lines)
    if not title:
        return []

    date_index, date_value = _first_line_match(
        lines, r"\d{1,2}\s+\w+\s+20\d{2},\s+\d{1,2}:\d{2}\s*(AM|PM)"
    )
    if date_index is None or not date_value:
        return []

    venue = _previous_venue_line(lines, date_index)
    address = lines[date_index - 1] if date_index >= 1 and venue != lines[date_index - 1] else None
    if not venue:
        return []

    event = _base_event(discovered, title)
    event.start = _parse_first_date(date_value)
    event.venue = venue
    event.address = address
    event.url = discovered.url
    event.category = "Concert"
    event.description = f"{title} at {venue}"
    return [event]


def _next_matching_line(lines: list[str], start: int, pattern: str) -> str | None:
    regex = re.compile(pattern)
    for line in lines[start : start + 5]:
        if regex.search(line):
            return line
    return None


def _previous_livenation_title(lines: list[str], ticket_index: int) -> str | None:
    ignored = {
        "Find Tickets",
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
        "Jan",
        "Feb",
        "Mar",
        "Apr",
        "May",
        "Jun",
        "Jul",
        "Aug",
        "Sep",
        "Oct",
        "Nov",
        "Dec",
    }
    for line in reversed(lines[max(0, ticket_index - 8) : ticket_index]):
        if line in ignored or re.fullmatch(r"\d{1,4}", line):
            continue
        return line
    return None


def _next_livenation_time_line(lines: list[str], start: int) -> str | None:
    for offset, line in enumerate(lines[start : start + 12]):
        if line != "Time:":
            continue
        if start + offset + 1 < len(lines):
            candidate = lines[start + offset + 1]
            if re.fullmatch(r"\d{1,2}(:\d{2})?\s*(am|pm|AM|PM)", candidate):
                return candidate
    return None


def _next_venue_like_line(lines: list[str], start: int) -> str | None:
    for line in lines[start : start + 8]:
        normalized = line.lower()
        if any(token in normalized for token in ("stadium", "arena", "bukit jalil")):
            return line
    return None


def _time_from_line(line: str | None) -> str | None:
    if not line:
        return None
    match = re.search(r"\d{1,2}:\d{2}\s*(am|pm|AM|PM)", line)
    return match.group(0) if match else None


def _line_after_label(lines: list[str], label: str) -> str | None:
    for index, line in enumerate(lines[:-1]):
        if line == label:
            return lines[index + 1]
    return None


def _line_index(lines: list[str], label: str) -> int | None:
    for index, line in enumerate(lines):
        if line == label:
            return index
    return None


def _first_line_match(lines: list[str], pattern: str) -> tuple[int | None, str | None]:
    regex = re.compile(pattern, re.IGNORECASE)
    for index, line in enumerate(lines):
        if regex.search(line):
            return index, line
    return None, None


def _first_index(lines: list[str], pattern: str) -> int | None:
    regex = re.compile(pattern)
    for index, line in enumerate(lines):
        if regex.fullmatch(line):
            return index
    return None


def _next_month_day_index(lines: list[str], start: int, month_names: set[str]) -> int | None:
    for index in range(start, len(lines) - 1):
        if lines[index] in month_names and re.fullmatch(r"\d{1,2}", lines[index + 1]):
            return index
    return None


def _section_lines(lines: list[str], start_label: str, end_label: str) -> list[str]:
    try:
        start = lines.index(start_label) + 1
    except ValueError:
        return []
    try:
        end = lines.index(end_label, start)
    except ValueError:
        end = len(lines)
    return lines[start:end]


def _first_heading(soup: BeautifulSoup) -> str | None:
    heading = soup.find(["h1", "h2"])
    if heading is None:
        return None
    return heading.get_text(" ", strip=True)


def _first_non_nav_line(lines: list[str]) -> str | None:
    ignored = {
        "Log In",
        "Sign Up",
        "English",
        "Indonesian",
        "\ufeff",
    }
    for line in lines:
        if line in ignored or line.startswith("#"):
            continue
        return line
    return None


def _previous_venue_line(lines: list[str], date_index: int) -> str | None:
    for line in reversed(lines[max(0, date_index - 8) : date_index]):
        if any(token in line.lower() for token in ("stadium", "arena", "bukit jalil")):
            return line
    return None


def _strip_starplanet_date_prefix(value: str) -> str:
    return _clean(re.sub(r"^\d{1,2}(?:\s*[&,-]\s*\d{1,2})*\s+\w+:\s*", "", value))


def _join_artist_tour(artist: str, tour: str) -> str:
    if not artist:
        return tour
    if not tour or artist.lower() in tour.lower():
        return artist if not tour else tour
    return f"{artist} {tour}"


def _text_lines(soup: BeautifulSoup) -> list[str]:
    return [line.strip() for line in soup.get_text("\n").splitlines() if line.strip()]


def _join_date_time(date_value: str, time_value: str | None) -> str:
    if not time_value:
        return date_value
    return f"{date_value} {time_value}"


def _strip_weekday(value: str) -> str:
    return re.sub(r"\s*\([^)]*\)", "", value).replace(",", " ").strip()


def _event_candidates(payload: Any) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    if isinstance(payload, list):
        for item in payload:
            candidates.extend(_event_candidates(item))
    elif isinstance(payload, dict):
        item_type = payload.get("@type") or payload.get("type")
        if isinstance(item_type, list):
            is_event = any(str(item).lower().endswith("event") for item in item_type)
        else:
            is_event = str(item_type).lower().endswith("event")
        if is_event or {"startDate", "start_date"}.intersection(payload):
            candidates.append(payload)
        if "datefrom" in payload and _event_title(payload):
            candidates.append(payload)
        if "row" in payload:
            candidates.extend(_event_candidates(payload["row"]))
        for key in (
            "@graph",
            "events",
            "data",
            "results",
            "items",
            "itemListElement",
            "item",
        ):
            if key in payload:
                candidates.extend(_event_candidates(payload[key]))
    return candidates


def _event_from_mapping(discovered: DiscoveredSource, data: dict[str, Any]) -> RawEvent:
    title = _event_title(data) or "Untitled event"
    event = _base_event(discovered, title)
    event.start = _parse_first_date(
        _nested(data, "startDate"),
        _nested(data, "start_date"),
        _nested(data, "start_date", "local"),
        _nested(data, "start", "local"),
        _nested(data, "start", "utc"),
        _nested(data, "datefrom"),
    )
    event.end = _parse_first_date(
        _nested(data, "endDate"),
        _nested(data, "end_date"),
        _nested(data, "end_date", "local"),
        _nested(data, "end", "local"),
        _nested(data, "end", "utc"),
        _nested(data, "dateto"),
    )
    event.url = _event_url(
        discovered,
        _nested(data, "url") or _nested(data, "event_url") or _nested(data, "link"),
    )
    event.category = _category_name(data)
    event.description = _nested(data, "description") or _nested(data, "summary") or _nested(data, "excerpt")
    event.venue = _location_name(data)
    event.address = None if _ignore_location_address(discovered) else _location_address(data)
    event.raw = data
    return event


def _event_title(data: dict[str, Any]) -> str | None:
    title = _nested(data, "name") or _nested(data, "title") or _nested(data, "titlename")
    if title:
        return re.sub(r"^BNPL\s*-\s*", "", title, flags=re.IGNORECASE)
    return None


def _event_url(discovered: DiscoveredSource, value: str | None) -> str | None:
    if not value:
        return None
    if value.startswith("event/") and "ticket2u.com.my" in discovered.url:
        return urljoin("https://www.ticket2u.com.my/", value)
    return urljoin(discovered.url, value)


def _location_name(data: dict[str, Any]) -> str | None:
    location = data.get("location") or data.get("venue")
    if isinstance(location, dict):
        return (
            _nested(location, "name")
            or _nested(location, "venue")
            or _nested(location, "localized_address_display")
        )
    if isinstance(location, str):
        return location
    return _nested(data, "locname")


def _location_address(data: dict[str, Any]) -> str | None:
    location = data.get("location") or data.get("venue")
    if not isinstance(location, dict):
        return None
    address = location.get("address")
    if isinstance(address, str):
        return address
    if isinstance(address, dict):
        parts = [
            address.get("streetAddress"),
            address.get("addressLocality"),
            address.get("addressRegion"),
            address.get("postalCode"),
            address.get("addressCountry"),
        ]
        return ", ".join(str(part) for part in parts if part)
    parts = [
        location.get("address"),
        location.get("city"),
        location.get("province"),
        location.get("zip"),
        location.get("country"),
    ]
    return ", ".join(str(part) for part in parts if part) or None
    return None


def _ignore_location_address(discovered: DiscoveredSource) -> bool:
    return "concerts50.com/venues/" in discovered.url


def _category_name(data: dict[str, Any]) -> str | None:
    categories = data.get("categories")
    if isinstance(categories, list) and categories:
        names = []
        for category in categories:
            if isinstance(category, dict):
                name = category.get("name")
                if name:
                    names.append(unescape(str(name)))
            elif isinstance(category, str):
                names.append(unescape(category))
        return ", ".join(names) or None
    return (
        _nested(data, "eventcat")
        or _nested(data, "eventsubcat")
        or _nested(data, "eventAttendanceMode")
        or _nested(data, "category")
    )


def _nested(data: dict[str, Any], *path: str) -> str | None:
    current: Any = data
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    if current is None:
        return None
    return str(current).strip() or None


def _find_text(element: ElementTree.Element, local_name: str) -> str | None:
    for child in element.iter():
        if child.tag.split("}")[-1] == local_name and child.text:
            return child.text.strip()
    return None


def _parse_first_date(*values: str | None) -> datetime | None:
    for value in values:
        if not value:
            continue
        try:
            has_weekday = any(
                day in value for day in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
            )
            if "," in value and has_weekday:
                return parsedate_to_datetime(value)
            return parse_datetime(value)
        except (TypeError, ValueError):
            continue
    return None


def _ical_datetime(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if hasattr(value, "dt") and isinstance(value.dt, datetime):
        return value.dt
    return None


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _clean(value: str) -> str:
    return " ".join(value.split())
