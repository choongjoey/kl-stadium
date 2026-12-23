import pytest
import requests

from kl_stadium_calendar.discover import discover_pages, discover_source
from kl_stadium_calendar.models import FetchResult, SourceConfig, SourceMethod


class FakeFetcher:
    def __init__(self, responses):
        self.responses = responses
        self.posted = []

    def get(self, url):
        return self.responses[url]

    def post_json(self, url, payload):
        self.posted.append((url, payload))
        return self.responses[(url, payload["data"]["currentpage"])]


def result(url, text, content_type="text/html"):
    return FetchResult(
        url=url,
        final_url=url,
        status_code=200,
        content_type=content_type,
        text=text,
    )


def test_prefers_ics_alternate_before_json_ld():
    html = """
    <html>
      <head>
        <link rel="alternate" type="application/rss+xml" href="/feed.xml">
        <link rel="alternate" type="text/calendar" href="/events.ics">
        <script type="application/ld+json">{"@type":"Event","name":"HTML Event"}</script>
      </head>
    </html>
    """
    fetcher = FakeFetcher(
        {
            "https://example.test/events": result("https://example.test/events", html),
            "https://example.test/feed.xml": result(
                "https://example.test/feed.xml", "<rss><channel /></rss>", "application/rss+xml"
            ),
            "https://example.test/events.ics": result(
                "https://example.test/events.ics", "BEGIN:VCALENDAR\nEND:VCALENDAR", "text/calendar"
            ),
        }
    )

    discovered = discover_source(SourceConfig("example", "Example", "https://example.test/events"), fetcher)

    assert discovered.method == SourceMethod.ICS
    assert discovered.url == "https://example.test/events.ics"


def test_uses_json_ld_before_html_fallback():
    html = '<script type="application/ld+json">{"@type":"Event","name":"JSON-LD Event"}</script>'
    fetcher = FakeFetcher({"https://example.test/events": result("https://example.test/events", html)})

    discovered = discover_source(SourceConfig("example", "Example", "https://example.test/events"), fetcher)

    assert discovered.method == SourceMethod.JSON_LD


def test_discovers_paginated_post_json_source():
    first = """
    {
      "data": [
        {"row": {"titlename": "First", "datefrom": "2026-06-06T20:00:00"}}
      ]
    }
    """
    second = """
    {
      "data": [
        {"row": {"titlename": "Second", "datefrom": "2026-06-07T20:00:00"}}
      ]
    }
    """
    fetcher = FakeFetcher(
        {
            ("https://example.test/api", 1): result("https://example.test/api", first, "application/json"),
            ("https://example.test/api", 2): result(
                "https://example.test/api", second, "application/json"
            ),
        }
    )
    source = SourceConfig(
        "example",
        "Example",
        "https://example.test/api",
        request_json={"method": "eventlisting", "data": {"currentpage": 1}},
        request_pages=2,
    )

    discovered = discover_source(source, fetcher)

    assert discovered.method == SourceMethod.API_JSON
    assert "First" in discovered.fetched.text
    assert "Second" in discovered.fetched.text


EVENT_PAGE = '<script type="application/ld+json">{"@type":"Event","name":"Show"}</script>'


class FlakyFetcher(FakeFetcher):
    def get(self, url):
        if url not in self.responses:
            raise requests.ConnectionError(url)
        return self.responses[url]


def sitemap(*urls):
    locs = "".join(f"<url><loc>{url}</loc></url>" for url in urls)
    return result("https://example.test/sitemap.xml", f"<?xml version='1.0'?><urlset>{locs}</urlset>", "text/xml")


def following(url="https://example.test/sitemap.xml", **kwargs):
    return SourceConfig("example", "Example", url, follow_links="/show/", **kwargs)


def test_follows_matching_sitemap_links_once():
    one, two = "https://example.test/show/a?x=1&y=2", "https://example.test/show/b"
    fetcher = FlakyFetcher(
        {
            "https://example.test/sitemap.xml": sitemap(
                one.replace("&", "&amp;"), two, two, "https://example.test/about"
            ),
            one: result(one, EVENT_PAGE),
            two: result(two, EVENT_PAGE),
        }
    )

    pages = discover_pages(following(), fetcher)

    assert [page.url for page in pages] == [one, two]
    assert {page.method for page in pages} == {SourceMethod.JSON_LD}


def test_follows_relative_links_from_html_index():
    fetcher = FlakyFetcher(
        {
            "https://example.test/": result(
                "https://example.test/", '<a href="/show/a#faq">A</a><a href="/news">News</a>'
            ),
            "https://example.test/show/a": result("https://example.test/show/a", "<h1>A</h1>"),
        }
    )

    pages = discover_pages(following("https://example.test/"), fetcher)

    assert [(page.url, page.method) for page in pages] == [
        ("https://example.test/show/a", SourceMethod.HTML)
    ]


def test_follow_links_tolerates_one_dead_page_but_not_most():
    urls = [f"https://example.test/show/{name}" for name in "abc"]
    responses = {"https://example.test/sitemap.xml": sitemap(*urls)}
    responses |= {url: result(url, EVENT_PAGE) for url in urls[:2]}

    assert len(discover_pages(following(), FlakyFetcher(responses))) == 2

    del responses[urls[1]]
    with pytest.raises(ValueError, match="only 1 of 3"):
        discover_pages(following(), FlakyFetcher(responses))


def test_follow_links_fails_loudly_when_index_is_empty_or_too_large():
    urls = [f"https://example.test/show/{name}" for name in "abc"]
    with pytest.raises(ValueError, match="no links"):
        discover_pages(
            following(), FlakyFetcher({"https://example.test/sitemap.xml": sitemap()})
        )
    with pytest.raises(ValueError, match="max_pages=2"):
        discover_pages(
            following(max_pages=2),
            FlakyFetcher({"https://example.test/sitemap.xml": sitemap(*urls)}),
        )
