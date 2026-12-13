import json

from kl_stadium_calendar.health import main
from kl_stadium_calendar.models import SourceConfig
from kl_stadium_calendar.pipeline import source_health_alerts


def test_alerts_only_for_sources_with_min_events():
    sources = [
        SourceConfig("ln", "Live Nation", "https://ln.test", min_events=1),
        SourceConfig("t2u", "Ticket2U", "https://t2u.test", min_events=1),
        SourceConfig("fam", "FAM", "https://fam.test"),
        SourceConfig("off", "Off", "https://off.test", enabled=False, min_events=1),
    ]
    reports = [
        {"id": "ln", "status": "ok", "raw_event_count": 0},
        {"id": "t2u", "status": "error", "error": "HTTPError: 403"},
        {"id": "fam", "status": "ok", "raw_event_count": 0},
        {"id": "off", "status": "skipped"},
    ]

    alerts = source_health_alerts(sources, reports)

    assert len(alerts) == 2
    assert alerts[0].startswith("ln: 0 raw events, expected at least 1")
    assert alerts[1] == "t2u: fetch failed (HTTPError: 403)"


def test_health_check_exit_code(tmp_path, capsys):
    path = tmp_path / "health.json"
    path.write_text(json.dumps({"event_count": 3, "alerts": []}))
    assert main([str(path)]) == 0

    path.write_text(json.dumps({"event_count": 3, "alerts": ["ln: 0 raw events"]}))
    assert main([str(path)]) == 1
    assert "::error title=Source health::ln: 0 raw events" in capsys.readouterr().out
