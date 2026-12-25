"""Read public results only. A source outage is never evidence of no award."""

import json
import re
import time
from datetime import UTC, date, datetime
from functools import lru_cache
from html import unescape

import requests
from bs4 import BeautifulSoup
from django.core.exceptions import ValidationError

from main.results import Claim
from main.results.calendar import KST

OFFICIAL_HOSTS = {
    "show-k-pop": {"www.arirang.com", "showkpop.com", "www.showkpop.com"},
    # www.sbs.co.kr hosts the dated channel schedule, the only official proof
    # that an SBS music show did not air.
    "the-show": {"programs.sbs.co.kr", "www.sbs.co.kr"},
    "show-champion": {"www.mbcplus.com"},
    "m-countdown": {"www.mnetplus.world"},
    "music-bank": {"program.kbs.co.kr", "pbbs.kbs.co.kr"},
    "music-core": {"program.imbc.com"},
    "inkigayo": {"programs.sbs.co.kr", "www.sbs.co.kr"},
}
REPORT_HOSTS = {
    "Soompi": {"www.soompi.com"},
    "Sports Kyunghyang": {"sports.khan.co.kr"},
}
# One traced winner report from these publishers meets the evidence rule.
TRUSTED_PUBLISHERS = {"Soompi"}
SHOWS = {
    "show-k-pop": ("SHOW K-POP", "쇼케이팝"),
    "the-show": ("The Show", "더쇼"),
    "show-champion": ("Show Champion", "쇼챔피언"),
    "m-countdown": ("M Countdown", "엠카운트다운"),
    "music-bank": ("Music Bank", "뮤직뱅크"),
    "music-core": ("Music Core", "쇼! 음악중심"),
    "inkigayo": ("Inkigayo", "인기가요"),
}
MBC = "https://www.mbcplus.com/web/program/"
INDEX = (
    MBC + "contentList.do?pageIndex=1&programInfoSeq=67&programMenuSeq=178"
    "&searchCondition=001005&searchKeyword=&seq=0"
)
SOOMPI = (
    "https://www.soompi.com/wp-json/wp/v2/posts?categories=21455"
    "&per_page=60&_fields=id,date_gmt,link,title,content"
)
SPORTS = "https://sports.khan.co.kr/rss/entertainment_"
# Preserve reviewed discovery links after the rolling feed drops them. Fetch
# and parse the actual article again, including any correction to its claim.
REVIEWED_REPORTS = {
    ("music-core", date(2026, 12, 12)): (
        "https://sports.khan.co.kr/article/202612130905003",
        datetime(2026, 12, 13, 9, 5, tzinfo=KST),
        "sports-khan",
    )
}


@lru_cache(maxsize=24)
def _download(url, minute):
    # Share feeds across show dates within one sweep. Never follow a feed redirect.
    for attempt in range(2):
        try:
            with requests.get(
                url,
                headers={"User-Agent": "KpopWins/1.0 (+https://kpopwins.info)"},
                timeout=(3, 8),
                stream=True,
                allow_redirects=False,
            ) as response:
                if response.status_code >= 500 and not attempt:
                    time.sleep(1)
                    continue
                if response.status_code != 200:
                    raise ValueError("HTTP failure")
                data = bytearray()
                for chunk in response.iter_content(65536):
                    data.extend(chunk)
                    if len(data) > 2_000_000:
                        raise ValueError("oversized result")
                return data.decode()
        except (requests.Timeout, requests.ConnectionError):
            if attempt:
                raise
            time.sleep(1)


def _read(url):
    return _download(url, int(time.monotonic() // 60))


def _credit(artist, song):
    # The bilingual Dec 9 announcement identifies both spellings of this pair.
    if artist in {"아일릿(ILLIT)", "아일릿"} and song == "체포하겠어":
        return dict(
            artist="ILLIT", song="You're Under Arrest", revision=f"{artist} / {song}"
        )
    return dict(artist=artist, song=song)


def _champion(day):
    index = BeautifulSoup(_read(INDEX), "html.parser")
    links = index.select("td.tit a[onclick]")
    if not links:
        raise ValueError("missing chart index")
    for link in links:
        row = link.find_parent("tr").find_all("td")
        if row[2].get_text(strip=True) != day.isoformat():
            continue
        if not re.fullmatch(r"SHOW CHAMPION \d+회 TOP5", link.get_text(strip=True)):
            continue
        match = re.search(r"fnGetForm\('178','001005',\s*'(\d+)'\)", link["onclick"])
        if not match:
            raise ValueError("missing chart id")
        url = MBC + "iframeContent.do?programMenuSeq=178&seq=" + match[1]
        chart = BeautifulSoup(_read(url), "html.parser")
        headers = [th.get_text(strip=True) for th in chart.select("table thead th")]
        if headers[:3] != ["순위", "곡명", "아티스트"] or headers[-1] != "총점":
            raise ValueError("unknown chart columns")
        winners = []
        for tr in chart.select("table tbody tr"):
            cells = [td.get_text(strip=True) for td in tr.find_all("td")]
            if cells and cells[0] == "1":
                if len(cells) != len(headers) or not cells[-1].isdigit():
                    raise ValueError("incomplete score")
                winners.append((cells[2], cells[1]))
        if not winners:
            continue
        [(artist, song)] = winners
        if not artist or not song:
            raise ValueError("empty winner")
        yield Claim(
            publisher="MBC Plus",
            kind="official",
            origin="mbc-plus",
            url=url,
            **_credit(artist, song),
        )


def _recent(published, day):
    # Both articles omit the year. Only infer it in this short publication window.
    return 0 <= (published.astimezone(KST).date() - day).days <= 2


def _phrase(pattern, text):
    return re.search(pattern, text, re.IGNORECASE)


def _soompi(slug, day):
    posts = json.loads(_read(SOOMPI))
    if not isinstance(posts, list):
        raise ValueError("missing posts")
    name = SHOWS[slug][0]
    show = re.escape(name)
    when = rf"{day:%B} {day.day}\b"
    for post in posts:
        published = datetime.fromisoformat(post["date_gmt"]).replace(tzinfo=UTC)
        if not _recent(published, day):
            continue
        # WordPress sometimes reuses an unrelated artist and song in the URL.
        title = unescape(post["title"]["rendered"]).replace("’", "'")
        headline = re.match(
            r"(?:Watch: )?(.{1,150}?) "
            r"(?:Takes?|Snags?|Scores?|Claims?|Earns?|Achieves?|Celebrates?) "
            r"([^;+]*\bWin\b[^;+]*)",
            title,
        )
        if not headline:
            continue
        quoted = re.findall(r"“([^”]+)”", headline[2])
        songs = [q for q in quoted if q != name]
        if name not in quoted or len(songs) > 1:
            continue
        # Headlines credit a soloist as "TXT's Yeonjun", the story as "Yeonjun".
        artist = headline[1].rpartition("'s ")[2]
        credit = re.escape(artist)
        body = BeautifulSoup(post["content"]["rendered"], "html.parser")
        story = " ".join(p.get_text() for p in body.find_all("p")).replace("’", "'")
        story = " ".join(story.split())
        won = _phrase(
            rf"(?:^|\s){credit} (?:ultimately )?(?:took|claimed) (?:home )?"
            r"(?:the (?:win|prize)|first place)\b"
            r"(?: with [^“”.!?]{0,40}“([^”]+?)[,.]?”)?",
            story,
        ) or _phrase(rf"\btrophy ultimately went to {credit}(?!\w)()", story)
        if not won:
            continue
        song = songs[0] if songs else won[1]
        if not song or not _phrase(rf"“{re.escape(song)}[,.]?”", story):
            continue
        online = bool(
            _phrase(
                rf"“{show}” did not air a new episode on {when}, "
                r"but the music show still announced this week's winner",
                story,
            )
        )
        if not (
            online
            or _phrase(rf"{when} episode of [^.!?]{{0,70}}\b{show}\b", story)
            or _phrase(
                rf"\bOn {when}, {credit} took first place on "
                rf"[^.!?]{{0,60}}\b{show}\b",
                story,
            )
        ):
            continue
        if not re.fullmatch(
            rf"https://www\.soompi\.com/article/{int(post['id'])}wpp/[\w%-]+",
            post["link"],
        ):
            raise ValueError("invalid article link")
        yield Claim(
            publisher="Soompi",
            kind="report",
            # Only a traced report can publish. Without a song in the headline
            # there is nothing to check the story against, so it needs review.
            origin="soompi" if songs else "",
            artist=artist,
            song=song,
            url=post["link"],
            published_at=published,
            online_only=online,
        )


def _sports(slug, day, section):
    feed = BeautifulSoup(_read(SPORTS + section), "xml")
    if not feed.select("rss channel"):
        raise ValueError("missing channel")
    show = re.escape(SHOWS[slug][1])
    candidates = {}
    for item in feed.find_all("item"):
        published = datetime.fromisoformat(item.find("date").text)
        if not published.tzinfo or not _recent(published, day):
            continue
        summary = item.title.text + item.description.text
        if not re.search(show, summary) or not re.search("1위|관왕", summary):
            continue
        url = item.guid.text
        if not re.fullmatch(r"https://sports\.khan\.co\.kr/article/\d{15}", url):
            raise ValueError("invalid article link")
        candidates[url] = published
    reviewed = REVIEWED_REPORTS.get((slug, day))
    if reviewed and not candidates and section == "music":
        candidates[reviewed[0]] = reviewed[1]
    for url, published in list(candidates.items())[:4]:
        page = BeautifulSoup(_read(url + "/amp"), "html.parser")
        paragraphs = page.select("[itemprop=articleBody] p")
        if not paragraphs:
            raise ValueError("missing article")
        for paragraph in paragraphs:
            match = re.match(
                rf"(?:그룹 )?([^.,]{{1,70}}?)[은는이가] (?:지난 )?{day.day}일 "
                rf"방송된 [^.]{{0,35}}‘{show}’에서 [^.]{{0,90}}?"
                r"‘([^‘’]+)’(?:으)?로 1위를 차지했다\.",
                " ".join(paragraph.get_text().split()),
            )
            if match:
                # The Korean and translated Dec 13 roundups share one upstream
                # release. Unreviewed articles can surface conflicts but cannot
                # independently corroborate until a reviewer traces their source.
                origin = reviewed[2] if reviewed and reviewed[0] == url else ""
                yield Claim(
                    publisher="Sports Kyunghyang",
                    kind="report",
                    origin=origin,
                    url=url,
                    **_credit(match[1], match[2]),
                    published_at=published,
                )
                break


def collect(slug: str, day: date) -> tuple[list[Claim], dict[str, str]]:
    from main.results.reconcile import validate_claim

    sources = {}
    if slug == "show-champion":
        sources["MBC Plus"] = _champion(day)
    sources["Soompi"] = _soompi(slug, day)
    for section in ("music", "tv"):
        sources[f"Sports Kyunghyang {section}"] = _sports(slug, day, section)
    claims = []
    statuses = {}
    # The programme's Dec 10 notice explicitly excludes the fan-voted GIFT
    # from the weekly chart and ends the 2026 season after episode 9.
    if slug == "show-k-pop" and day in {
        date(2026, 12, 14),
        date(2026, 12, 21),
        date(2026, 12, 28),
    }:
        claims.append(
            Claim(
                publisher="SHOW K-POP",
                kind="official",
                origin="Arirang",
                url="https://showkpop.com/",
                revision="2026-12-10 EP.9 schedule",
                outcome="special" if day.day == 14 else "cancelled",
            )
        )
        statuses["Arirang schedule"] = "ok"
    for source, rows in sources.items():
        try:
            found = list(rows)
            for row in found:
                validate_claim(slug, row)
            claims.extend(row for row in found if row not in claims)
            statuses[source] = "ok" if found else "missing"
        except requests.RequestException:
            statuses[source] = "network failure"
        except (ValidationError, ValueError, TypeError, LookupError, AttributeError):
            statuses[source] = "unavailable or invalid source"
    return claims, statuses
