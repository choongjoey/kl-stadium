from __future__ import annotations

from datetime import datetime
from pathlib import Path
from traceback import format_exception_only

from .config import load_blocklist, load_small_event_filter, load_sources
from .dedupe import dedupe_events
from .discover import discover_pages
from .extract import extract_events
from .fetch import Fetcher
from .manual import load_manual_events
from .models import RawEvent, SourceConfig
from .normalize import MALAYSIA_TZ, normalize_events
from .publish import write_outputs


def run_pipeline(
    source_config: Path,
    output_dir: Path,
    now: datetime | None = None,
    manual_events_path: Path | None = None,
    blocklist_path: Path | None = None,
) -> int:
    sources = load_sources(source_config)
    source_map = {source.id: source for source in sources}
    fetcher = Fetcher()
    raw_events: list[RawEvent] = []
    source_reports: list[dict[str, object]] = []

    manual_sources, manual_events, manual_reports = load_manual_events(
        manual_events_path or Path("data/manual_events.json")
    )
    for source in manual_sources:
        source_map[source.id] = source
    raw_events.extend(manual_events)
    source_reports.extend(manual_reports)

    for source in sources:
        if not source.enabled:
            source_reports.append(
                {
                    "id": source.id,
                    "name": source.name,
                    "status": "skipped",
                    "url": source.url,
                    "reason": source.note or "disabled in source registry",
                }
            )
            continue
        try:
            pages = discover_pages(source, fetcher)
            extracted = [event for page in pages for event in extract_events(page)]
            raw_events.extend(extracted)
            source_reports.append(
                {
                    "id": source.id,
                    "name": source.name,
                    "status": "ok",
                    "url": source.url,
                    "final_url": source.url if source.follow_links else pages[0].url,
                    "method": pages[0].method.value,
                    "reason": pages[0].reason,
                    "raw_event_count": len(extracted),
                }
            )
        except Exception as error:  # noqa: BLE001 - source isolation is intentional here.
            source_reports.append(
                {
                    "id": source.id,
                    "name": source.name,
                    "status": "error",
                    "url": source.url,
                    "error": "".join(format_exception_only(type(error), error)).strip(),
                }
            )

    run_at = now or datetime.now(MALAYSIA_TZ)
    dropped_small: list[str] = []
    events = dedupe_events(
        normalize_events(
            raw_events,
            source_map,
            run_at,
            blocked=load_blocklist(blocklist_path or Path("data/blocked_events.json")),
            small_filter=load_small_event_filter(Path("data/small_event_keywords.json")),
            dropped_small=dropped_small,
        )
    )
    alerts = source_health_alerts(sources, source_reports)
    write_outputs(
        output_dir, events, source_reports, run_at, filtered_small=dropped_small, alerts=alerts
    )
    return 0 if events or any(report["status"] == "ok" for report in source_reports) else 1


def source_health_alerts(
    sources: list[SourceConfig], source_reports: list[dict[str, object]]
) -> list[str]:
    """Sources marked with min_events that errored or came back thinner than expected.

    A source that silently returns nothing (site redesign, moved endpoint) is how the BTS
    shows were missed; these alerts fail the workflow after publishing.
    """
    reports = {report["id"]: report for report in source_reports}
    alerts: list[str] = []
    for source in sources:
        report = reports.get(source.id)
        if not source.enabled or source.min_events <= 0 or report is None:
            continue
        if report["status"] == "error":
            alerts.append(f"{source.id}: fetch failed ({report.get('error')})")
            continue
        count = int(report.get("raw_event_count") or 0)
        if count < source.min_events:
            alerts.append(
                f"{source.id}: {count} raw events, expected at least {source.min_events} "
                f"({source.url})"
            )
    return alerts
