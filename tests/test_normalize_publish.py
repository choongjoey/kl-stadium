import hashlib
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from kl_stadium_calendar.config import load_blocklist
from icalendar import Calendar

from kl_stadium_calendar.dedupe import dedupe_events
from kl_stadium_calendar.models import RawEvent, SourceConfig, SourceMethod
from kl_stadium_calendar.normalize import MALAYSIA_TZ, normalize_events
from kl_stadium_calendar.publish import write_outputs


def raw(title, source_id="official"):
    return RawEvent(
        title=title,
        source_id=source_id,
        source_name="Official",
        source_url="https://example.test/event",
        method=SourceMethod.JSON_LD,
        start=datetime(2026, 9, 27, 20, 0, tzinfo=MALAYSIA_TZ),
        venue="TM Stadium Nasional",
        url="https://example.test/event",
    )


def test_filters_past_and_accepts_venue_alias():
    sources = {"official": SourceConfig("official", "Official", "https://example.test", priority=10)}

    events = normalize_events(
        [raw("Post Malone")],
        sources,
        now=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
    )

    assert len(events) == 1
    assert events[0].venue == "Bukit Jalil National Stadium"


def test_keeps_specific_bukit_jalil_venue():
    sources = {"official": SourceConfig("official", "Official", "https://example.test", priority=10)}
    item = raw("ONE OK ROCK")
    item.venue = "Axiata Arena"

    events = normalize_events(
        [item],
        sources,
        now=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
    )

    assert len(events) == 1
    assert events[0].venue == "Unifi Arena"


def test_preserves_stable_id_across_arena_rename():
    sources = {"official": SourceConfig("official", "Official", "https://example.test", priority=10)}
    item = raw("ONE OK ROCK")
    item.venue = "Axiata Arena"

    events = normalize_events(
        [item],
        sources,
        now=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
    )

    old_key = "2026-09-27|axiata arena|one ok rock"
    old_digest = hashlib.sha1(old_key.encode("utf-8")).hexdigest()[:16]
    assert events[0].venue == "Unifi Arena"
    assert events[0].id == f"{old_digest}@kl-stadium-calendar"


def test_dedupes_same_event_same_date():
    sources = {
        "official": SourceConfig("official", "Official", "https://example.test", priority=10),
        "aggregator": SourceConfig("aggregator", "Aggregator", "https://example.test", priority=80),
    }
    event_a = raw("Post Malone", "official")
    event_b = raw("Post Malone Live in Malaysia", "aggregator")

    events = dedupe_events(
        normalize_events(
            [event_a, event_b],
            sources,
            now=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
        )
    )

    assert len(events) == 1
    assert len(events[0].sources) == 2


def test_dedupes_titles_with_venue_suffixes():
    sources = {
        "official": SourceConfig("official", "Official", "https://example.test", priority=10),
        "aggregator": SourceConfig("aggregator", "Aggregator", "https://example.test", priority=80),
    }
    event_a = raw("EXO PLANET #6 - EXhOrizon in KUALA LUMPUR", "official")
    event_a.venue = "National Hockey Stadium"
    event_b = raw("EXO @ National Hockey Stadium", "aggregator")
    event_b.venue = "National Hockey Stadium"

    events = dedupe_events(
        normalize_events(
            [event_a, event_b],
            sources,
            now=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
        )
    )

    assert len(events) == 1
    assert len(events[0].sources) == 2


def test_dedupes_generic_event_listing_title():
    sources = {
        "official": SourceConfig("official", "Official", "https://example.test", priority=10),
        "aggregator": SourceConfig("aggregator", "Aggregator", "https://example.test", priority=80),
    }
    event_a = raw("EXO PLANET #6 - EXhOrizon in KUALA LUMPUR", "official")
    event_a.venue = "National Hockey Stadium"
    event_b = raw("EXO Concert 2026 (Kuala Lumpur, Malaysia)", "aggregator")
    event_b.venue = "National Hockey Stadium"

    events = dedupe_events(
        normalize_events(
            [event_a, event_b],
            sources,
            now=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
        )
    )

    assert len(events) == 1
    assert len(events[0].sources) == 2


def test_dedupes_stylized_artist_name_listing():
    sources = {
        "official": SourceConfig("official", "Official", "https://example.test", priority=10),
        "aggregator": SourceConfig("aggregator", "Aggregator", "https://example.test", priority=80),
    }
    event_a = raw("DATO M.N47IR CIPTA 4", "official")
    event_a.venue = "Axiata Arena"
    event_a.start = datetime(2026, 5, 16, 20, 30, tzinfo=MALAYSIA_TZ)
    event_a.end = datetime(2026, 5, 16, 23, 0, tzinfo=MALAYSIA_TZ)
    event_b = raw("M. Nasir", "aggregator")
    event_b.venue = "Axiata Arena"
    event_b.start = datetime(2026, 5, 16, 20, 30, tzinfo=MALAYSIA_TZ)

    events = dedupe_events(
        normalize_events(
            [event_a, event_b],
            sources,
            now=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
        )
    )

    assert len(events) == 1
    assert len(events[0].sources) == 2
    assert events[0].end == datetime(2026, 5, 16, 23, 0, tzinfo=MALAYSIA_TZ)
    assert events[0].venue == "Unifi Arena"


def test_keeps_distinct_overlapping_events():
    sources = {
        "official": SourceConfig("official", "Official", "https://example.test", priority=10),
        "aggregator": SourceConfig("aggregator", "Aggregator", "https://example.test", priority=80),
    }
    event_a = raw("Post Malone", "official")
    event_a.venue = "Axiata Arena"
    event_a.start = datetime(2026, 9, 27, 20, 0, tzinfo=MALAYSIA_TZ)
    event_a.end = datetime(2026, 9, 27, 22, 30, tzinfo=MALAYSIA_TZ)
    event_b = raw("Corporate Dinner", "aggregator")
    event_b.venue = "Axiata Arena"
    event_b.start = datetime(2026, 9, 27, 20, 30, tzinfo=MALAYSIA_TZ)
    event_b.end = datetime(2026, 9, 27, 23, 0, tzinfo=MALAYSIA_TZ)

    events = dedupe_events(
        normalize_events(
            [event_a, event_b],
            sources,
            now=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
        )
    )

    assert len(events) == 2


def test_drops_known_non_stadium_ticket2u_event():
    sources = {"ticket2u": SourceConfig("ticket2u", "Ticket2U", "https://example.test", priority=18)}
    item = raw("LGRA x MITOGELS Sub 2.30 Half Marathon Training Running Class", "ticket2u")
    item.venue = "Bukit Jalil"
    item.url = (
        "https://www.ticket2u.com.my/event/50519/"
        "lgra-x-mitogels-sub-2.30-half-marathon-training-running-class"
    )

    events = normalize_events(
        [item],
        sources,
        now=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
        blocked=load_blocklist(Path("data/blocked_events.json")),
    )

    assert events == []


def test_blocklist_file_bans_walk_strong():
    sources = {"ticket2u": SourceConfig("ticket2u", "Ticket2U", "https://example.test", priority=18)}
    item = raw("Walk Strong After Work with Coach Lucky", "ticket2u")
    item.url = "https://www.ticket2u.com.my/event/53188/walk-strong-after-work-with-coach-lucky"
    now = datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur"))

    assert normalize_events([item], sources, now=now) != []
    assert normalize_events([item], sources, now=now, blocked=load_blocklist(Path("data/blocked_events.json"))) == []


def test_merged_renamed_arena_event_uses_canonical_location(tmp_path):
    sources = {
        "ticket2u": SourceConfig("ticket2u", "Ticket2U", "https://example.test", priority=18),
        "concerts50": SourceConfig("concerts50", "Concerts50", "https://example.test", priority=88),
    }
    ticket2u = raw("DATO M.N47IR CIPTA 4", "ticket2u")
    ticket2u.venue = "Axiata Arena"
    ticket2u.start = datetime(2026, 7, 4, 20, 30, tzinfo=MALAYSIA_TZ)
    ticket2u.end = datetime(2026, 7, 4, 23, 0, tzinfo=MALAYSIA_TZ)
    concerts50 = raw("M. Nasir", "concerts50")
    concerts50.venue = "Axiata Arena"
    concerts50.start = datetime(2026, 7, 4, 20, 30, tzinfo=MALAYSIA_TZ)

    events = dedupe_events(
        normalize_events(
            [ticket2u, concerts50],
            sources,
            now=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
        )
    )

    write_outputs(tmp_path, events, [{"id": "ticket2u", "status": "ok"}])

    calendar = Calendar.from_ical((tmp_path / "events.ics").read_bytes())
    vevent = next(component for component in calendar.walk() if component.name == "VEVENT")
    assert len(events) == 1
    assert events[0].venue == "Unifi Arena"
    assert events[0].address is None
    assert str(vevent.get("location")) == "Unifi Arena"


def test_writes_valid_calendar(tmp_path):
    sources = {"official": SourceConfig("official", "Official", "https://example.test", priority=10)}
    events = normalize_events(
        [raw("Post Malone")],
        sources,
        now=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
    )

    write_outputs(tmp_path, events, [{"id": "official", "status": "ok"}])

    calendar = Calendar.from_ical((tmp_path / "events.ics").read_bytes())
    vevents = [component for component in calendar.walk() if component.name == "VEVENT"]
    assert len(vevents) == 1
    assert str(vevents[0].get("summary")) == "Post Malone"
    assert str(calendar.get("x-published-ttl")) == "PT6H"
    assert b"REFRESH-INTERVAL;VALUE=DURATION:PT6H" in (tmp_path / "events.ics").read_bytes()


def test_writes_multi_day_events_as_all_day(tmp_path):
    sources = {"official": SourceConfig("official", "Official", "https://example.test", priority=10)}
    item = raw("Malaysia Autoshow")
    item.start = datetime(2026, 9, 27, 10, 0, tzinfo=MALAYSIA_TZ)
    item.end = datetime(2026, 9, 29, 18, 0, tzinfo=MALAYSIA_TZ)
    events = normalize_events(
        [item],
        sources,
        now=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
    )

    write_outputs(tmp_path, events, [{"id": "official", "status": "ok"}])

    ics = (tmp_path / "events.ics").read_bytes()
    calendar = Calendar.from_ical(ics)
    vevent = next(component for component in calendar.walk() if component.name == "VEVENT")
    assert vevent.decoded("dtstart") == date(2026, 9, 27)
    assert vevent.decoded("dtend") == date(2026, 9, 30)
    assert b"DTSTART;VALUE=DATE:20260927" in ics
    assert b"DTEND;VALUE=DATE:20260930" in ics


def test_writes_midnight_ended_multi_day_events_with_exclusive_end_date(tmp_path):
    sources = {"official": SourceConfig("official", "Official", "https://example.test", priority=10)}
    item = raw("Tournament")
    item.start = datetime(2026, 9, 27, 10, 0, tzinfo=MALAYSIA_TZ)
    item.end = datetime(2026, 9, 29, 0, 0, tzinfo=MALAYSIA_TZ)
    events = normalize_events(
        [item],
        sources,
        now=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
    )

    write_outputs(tmp_path, events, [{"id": "official", "status": "ok"}])

    calendar = Calendar.from_ical((tmp_path / "events.ics").read_bytes())
    vevent = next(component for component in calendar.walk() if component.name == "VEVENT")
    assert vevent.decoded("dtstart") == date(2026, 9, 27)
    assert vevent.decoded("dtend") == date(2026, 9, 29)


def test_preserves_timed_overnight_events(tmp_path):
    sources = {"official": SourceConfig("official", "Official", "https://example.test", priority=10)}
    item = raw("Late Night Concert")
    item.start = datetime(2026, 9, 27, 20, 30, tzinfo=MALAYSIA_TZ)
    item.end = datetime(2026, 9, 28, 1, 0, tzinfo=MALAYSIA_TZ)
    events = normalize_events(
        [item],
        sources,
        now=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
    )

    write_outputs(tmp_path, events, [{"id": "official", "status": "ok"}])

    ics = (tmp_path / "events.ics").read_bytes()
    calendar = Calendar.from_ical(ics)
    vevent = next(component for component in calendar.walk() if component.name == "VEVENT")
    assert vevent.decoded("dtstart") == datetime(2026, 9, 27, 20, 30, tzinfo=MALAYSIA_TZ)
    assert vevent.decoded("dtend") == datetime(2026, 9, 28, 1, 0, tzinfo=MALAYSIA_TZ)
    assert b"DTSTART;VALUE=DATE" not in ics
    assert b"DTEND;VALUE=DATE" not in ics


def test_writes_static_host_headers(tmp_path):
    write_outputs(tmp_path, [], [{"id": "official", "status": "ok"}])

    headers = (tmp_path / "_headers").read_text(encoding="utf-8")
    assert "/events.ics" in headers
    assert "Content-Type: text/calendar; charset=utf-8" in headers


def test_drops_end_before_start():
    sources = {"official": SourceConfig("official", "Official", "https://example.test", priority=10)}
    item = raw("Post Malone")
    item.end = datetime(2026, 9, 27, 0, 0, tzinfo=MALAYSIA_TZ)

    events = normalize_events(
        [item],
        sources,
        now=datetime(2026, 1, 1, tzinfo=ZoneInfo("Asia/Kuala_Lumpur")),
    )

    assert events[0].end is None


def test_health_lists_failed_and_empty_sources(tmp_path):
    reports = [
        {"id": "a", "status": "ok", "raw_event_count": 3},
        {"id": "b", "status": "ok", "raw_event_count": 0},
        {"id": "c", "status": "error", "error": "boom"},
    ]
    write_outputs(tmp_path, [], reports, datetime(2026, 1, 1, tzinfo=MALAYSIA_TZ))
    import json

    health = json.loads((tmp_path / "health.json").read_text())
    assert health["failed_sources"] == ["c"]
    assert health["empty_sources"] == ["b"]


def test_cleans_songkick_title_suffix_and_utm_params():
    sources = {"official": SourceConfig("official", "Official", "https://example.test", priority=18)}
    item = raw("Westlife @ Unifi Arena")
    item.venue = "Unifi Arena"
    item.url = "https://www.songkick.com/concerts/1-x?utm_medium=organic&utm_source=microformat"

    [event] = normalize_events([item], sources, now=datetime(2026, 1, 1, tzinfo=MALAYSIA_TZ))

    assert event.title == "Westlife"
    assert event.url == "https://www.songkick.com/concerts/1-x"


def test_small_event_keywords_only_apply_to_scoped_sources():
    sources = {
        "ticket2u-sports": SourceConfig("ticket2u-sports", "T2U", "https://example.test", priority=18),
        "songkick": SourceConfig("songkick", "SK", "https://example.test", priority=18),
    }
    now = datetime(2026, 1, 1, tzinfo=MALAYSIA_TZ)
    small = (frozenset({"ticket2u-sports"}), ("walk", "class"))
    walk = raw("Walk Strong After Work with Coach Lucky", "ticket2u-sports")
    classic = raw("Asia Classic Football Final", "ticket2u-sports")
    other = raw("Moon Walk Live", "songkick")
    dropped: list[str] = []

    events = normalize_events([walk, classic, other], sources, now=now, small_filter=small, dropped_small=dropped)

    assert sorted(e.title for e in events) == ["Asia Classic Football Final", "Moon Walk Live"]
    assert dropped == ["2026-09-27 Walk Strong After Work with Coach Lucky"]


def test_dedupe_takes_real_time_over_date_only_placeholder():
    from datetime import timedelta

    sources = {
        "ln": SourceConfig("ln", "Live Nation", "https://ln.test", priority=10),
        "sk": SourceConfig("sk", "Songkick", "https://sk.test", priority=40),
    }
    tba = datetime(2027, 1, 14, tzinfo=MALAYSIA_TZ)
    raw = [
        RawEvent("Westlife 25: The Anniversary World Tour", "ln", "Live Nation", "https://ln.test",
                 SourceMethod.API_JSON, start=tba, end=tba + timedelta(days=1), venue="Unifi Arena"),
        RawEvent("Westlife @ Unifi Arena", "sk", "Songkick", "https://sk.test",
                 SourceMethod.JSON_LD, start=datetime(2027, 1, 14, 19, 0), venue="Axiata Arena"),
    ]

    events = dedupe_events(normalize_events(raw, sources, datetime(2026, 12, 13, tzinfo=MALAYSIA_TZ)))

    assert len(events) == 1
    assert events[0].start == datetime(2027, 1, 14, 19, 0, tzinfo=MALAYSIA_TZ)
    assert events[0].end is None
    assert len(events[0].sources) == 2


def test_dedupe_matches_dotted_initials():
    sources = {
        "t2u": SourceConfig("t2u", "Ticket2U", "https://t2u.test", priority=18),
        "sk": SourceConfig("sk", "Songkick", "https://sk.test", priority=70),
    }

    def merged(first, second):
        raw = [
            RawEvent(first, "t2u", "Ticket2U", "https://t2u.test", SourceMethod.API_JSON,
                     start=datetime(2027, 6, 12, 18, 0), venue="TM Stadium Nasional"),
            RawEvent(second, "sk", "Songkick", "https://sk.test", SourceMethod.JSON_LD,
                     start=datetime(2027, 6, 12, 19, 0), venue="TM National Stadium"),
        ]
        now = datetime(2026, 12, 14, tzinfo=MALAYSIA_TZ)
        return dedupe_events(normalize_events(raw, sources, now))

    title = "AR RAHMAN THE WONDERMENT TOUR KUALA LUMPUR"
    for other in ("A.R. Rahman", "A. R. Rahman", "A.R Rahman"):
        events = merged(title, other)
        assert len(events) == 1, other
        assert events[0].start.hour == 18
        assert len(events[0].sources) == 2
    assert len(merged(title, "A.R. Ahmad")) == 2


def test_keeps_todays_events_after_start_time_and_drops_yesterdays():
    sources = {"official": SourceConfig("official", "Official", "https://example.test", priority=10)}
    now = datetime(2026, 12, 20, 4, 38, tzinfo=MALAYSIA_TZ)
    date_only = raw("A-Lin Journey World Tour")
    date_only.start = datetime(2026, 12, 20, 0, 0, tzinfo=MALAYSIA_TZ)
    yesterday = raw("Yesterday Show")
    yesterday.start = datetime(2026, 12, 19, 20, 0, tzinfo=MALAYSIA_TZ)
    festival = raw("Multi Day Festival")
    festival.start = datetime(2026, 12, 18, 10, 0, tzinfo=MALAYSIA_TZ)
    festival.end = datetime(2026, 12, 21, 22, 0, tzinfo=MALAYSIA_TZ)

    events = normalize_events([date_only, yesterday, festival], sources, now=now)

    assert sorted(event.title for event in events) == ["A-Lin Journey World Tour", "Multi Day Festival"]


def test_drops_placeholder_end_of_day():
    sources = {"official": SourceConfig("official", "Official", "https://example.test", priority=10)}
    now = datetime(2026, 12, 22, 4, 0, tzinfo=MALAYSIA_TZ)
    event = raw("Songs That Keep Us Together")
    event.start = datetime(2027, 2, 27, 20, 0, tzinfo=MALAYSIA_TZ)
    event.end = datetime(2027, 2, 27, 23, 59, 59, tzinfo=MALAYSIA_TZ)

    assert normalize_events([event], sources, now=now)[0].end is None


def test_dedupe_ignores_trailing_country_tag():
    sources = {"official": SourceConfig("official", "Official", "https://example.test", priority=10)}
    now = datetime(2026, 12, 22, 4, 0, tzinfo=MALAYSIA_TZ)
    events = []
    for title in ("BIGBANG (Korea)", "BIGBANG 2026-2027 WORLD TOUR < XX : COSMOS > IN KUALA LUMPUR"):
        event = raw(title)
        event.start = datetime(2027, 1, 9, 20, 0, tzinfo=MALAYSIA_TZ)
        events.append(event)

    assert len(dedupe_events(normalize_events(events, sources, now=now))) == 1
