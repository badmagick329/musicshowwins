"""Replay public pages at the HTTP boundary. No catalogue or network access."""

import json
from datetime import UTC, date, datetime
from io import StringIO
from unittest.mock import Mock, patch

import pytest
import requests
from django.core.management import call_command

from main.models import MusicShow
from main.results import providers
from main.results.providers import INDEX, MBC, SOOMPI, SPORTS, collect

CHART = MBC + "iframeContent.do?programMenuSeq=178&seq=191800"
ARTICLE = "https://sports.khan.co.kr/article/202612130905003"
WED = date(2026, 12, 9)
SAT = date(2026, 12, 12)
INDEX_ROW = """
<table><tr><td>329</td><td class="tit">
<a onclick="javascript:fnGetForm('178','001005', '191800'); return false;">
SHOW CHAMPION 622회 TOP5</a></td><td>2026-12-09</td></tr></table>"""
RANK = """
<table><thead><tr><th>순위</th><th>곡명</th><th>아티스트</th><th>총점</th></tr></thead>
<tbody><tr><td>1</td><td>체포하겠어&nbsp;</td><td>아일릿(ILLIT)</td><td>5276</td></tr>
<tr><td>2</td><td>Waking Up The City</td><td>EXO-KASE</td><td>4015</td></tr>
</tbody></table>"""
RSS = f"""
<rss xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><item>
<title>아일릿, 이번엔 ‘8관왕’</title><guid>{ARTICLE}</guid>
<description>쇼! 음악중심 1위</description>
<dc:date>2026-12-13T09:05:00+09:00</dc:date></item></channel></rss>"""
ROUNDUP = """
<div itemprop="articleBody"><p>아일릿은 지난 12일 방송된 MBC ‘쇼! 음악중심’에서
미니 5집 ‘BREAK EVEN’ 타이틀곡 ‘체포하겠어’로 1위를 차지했다.</p></div>"""


def post(number, published, title, body):
    return json.dumps(
        [
            {
                "id": number,
                "date_gmt": published,
                "link": f"https://www.soompi.com/article/{number}wpp/unrelated-slug",
                "title": {"rendered": title},
                "content": {"rendered": f"<p>{body}</p>"},
            }
        ]
    )


RECAP = post(
    1896637,
    "2026-12-13T01:16:32",
    "Watch: ILLIT Snags 8th Win For “You’re Under Arrest” On “Music Core”",
    "On the December 12 episode of MBC’s “<a>Music Core</a>,” the candidates "
    "for first place included ILLIT’s “You’re Under Arrest.” "
    "ILLIT ultimately took the win with 7,935 points.",
)


@pytest.fixture
def pages(monkeypatch):
    mapping = {
        INDEX: INDEX_ROW,
        CHART: RANK,
        SOOMPI: RECAP,
        SPORTS + "music": RSS,
        SPORTS + "tv": RSS,
        ARTICLE + "/amp": ROUNDUP,
    }

    def get(url, **kwargs):
        assert kwargs["timeout"] and not kwargs["allow_redirects"]
        payload = mapping[url]
        if isinstance(payload, Exception):
            raise payload
        response = requests.Response()
        response.status_code = 200
        response._content = payload.encode()
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests, "get", Mock(side_effect=get))
    monkeypatch.setattr(providers.time, "sleep", Mock())
    providers._download.cache_clear()
    yield mapping
    providers._download.cache_clear()


def test_music_core_next_day_recap_and_roundup_two_origins(pages):
    rows, status = collect("music-core", SAT)
    assert set(status.values()) == {"ok"}
    assert [r.origin for r in rows] == ["soompi-recap", "sports-khan"]
    assert {(r.artist, r.song) for r in rows} == {("ILLIT", "You're Under Arrest")}
    assert rows[1].revision == "아일릿 / 체포하겠어"
    assert rows[1].url == ARTICLE
    assert all(r.published_at.day == 13 for r in rows)
    assert requests.get.call_count == 4


def test_unknown_roundup_is_for_review_only(pages):
    other = ARTICLE[:-1] + "4"
    pages[SPORTS + "music"] = RSS.replace(ARTICLE, other)
    pages[SPORTS + "tv"] = pages[SPORTS + "music"]
    pages[other + "/amp"] = ROUNDUP
    [_, story], _ = collect("music-core", SAT)
    assert story.origin == ""


def test_reviewed_link_survives_feed_expiry_but_still_checks_article(pages):
    pages[SPORTS + "music"] = pages[SPORTS + "tv"] = "<rss><channel/></rss>"
    rows, _ = collect("music-core", SAT)
    assert [row.url for row in rows if row.origin == "sports-khan"] == [ARTICLE]
    pages[ARTICLE + "/amp"] = "<div>retracted</div>"
    providers._download.cache_clear()
    rows, status = collect("music-core", SAT)
    assert [row.publisher for row in rows] == ["Soompi"]
    assert status["Sports Kyunghyang music"] == "unavailable or invalid source"


@pytest.mark.django_db
def test_arirang_special_is_not_a_chart_trophy(pages):
    with patch(
        "django.utils.timezone.now", return_value=datetime(2026, 12, 15, tzinfo=UTC)
    ):
        result = replay("show-k-pop", date(2026, 12, 14))
    assert result["reason"] == "special"
    assert [c["outcome"] for c in result["claims"]] == ["special"]


def replay(slug, day):
    MusicShow.objects.get_or_create(slug=slug, defaults={"name": slug})
    output = StringIO()
    call_command(
        "collect_results",
        "--show",
        slug,
        "--date",
        str(day),
        "--dry-run",
        stdout=output,
    )
    return json.loads(output.getvalue().splitlines()[0])


def test_online_music_bank_without_broadcast(pages):
    pages[SOOMPI] = post(
        1896435,
        "2026-12-11T10:05:08",
        "EXO-KASE Takes 1st Win For “Waking Up The City” On “Music Bank”",
        "EXO-KASE won for “Waking Up The City”! KBS 2TV’s “<a>Music Bank</a>” "
        "did not air a new episode on December 11, but the music show still "
        "announced this week’s winner on its official website. "
        "EXO-KASE took the win with 7,232 points.",
    )
    [row], _ = collect("music-bank", date(2026, 12, 11))
    assert (row.artist, row.song) == ("EXO-KASE", "Waking Up The City")
    assert row.online_only
    assert row.origin == "kbs-chart"


def test_rank_one_from_exact_episode_even_when_news_down(pages):
    pages[SOOMPI] = requests.Timeout("private detail")
    [row], status = collect("show-champion", WED)
    assert (row.kind, row.url) == ("official", CHART)
    assert (row.artist, row.song) == ("ILLIT", "You're Under Arrest")
    assert status["Soompi"] == "network failure"
    providers.time.sleep.assert_called_once_with(1)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("url", "payload"),
    [
        (INDEX, INDEX_ROW.replace("12-09", "12-02")),
        (INDEX, "<html>blocked</html>"),
        (CHART, RANK.replace("곡명", "other")),
        (CHART, RANK.replace("<td>1", "<td>3")),
        (CHART, RANK.replace("5276", "pending")),
        (CHART, requests.Timeout()),
    ],
)
def test_never_infer_an_official_winner(pages, url, payload):
    pages[url] = payload
    result = replay("show-champion", WED)
    assert not result["claims"] and result["checks"]["MBC Plus"] != "ok"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("url", "payload", "remaining"),
    [
        (SOOMPI, "{", "Sports Kyunghyang"),
        (SOOMPI, RECAP.replace("12 episode", "5 episode"), "Sports Kyunghyang"),
        (SOOMPI, RECAP.replace("took the win", "performed"), "Sports Kyunghyang"),
        (SOOMPI, RECAP.replace("Music Core", "Music Bank"), "Sports Kyunghyang"),
        (SOOMPI, requests.Timeout(), "Sports Kyunghyang"),
        (ARTICLE + "/amp", ROUNDUP.replace("12일", "5일"), "Soompi"),
        (ARTICLE + "/amp", ROUNDUP.replace("차지했다", "후보"), "Soompi"),
        (ARTICLE + "/amp", "<div>blocked</div>", "Soompi"),
        (ARTICLE + "/amp", requests.Timeout(), "Soompi"),
    ],
)
def test_bad_report_does_not_suppress_the_other(pages, url, payload, remaining):
    pages[url] = payload
    [row] = replay("music-core", SAT)["claims"]
    assert row["publisher"] == remaining
