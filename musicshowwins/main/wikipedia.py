"""Revision-aware Wikipedia import services.

The importer intentionally keeps the network and parsing code independent from
the management command.  That makes the parser useful with saved fixtures and
keeps a failed page from partially changing the domain tables.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date, timedelta
from datetime import datetime as naive_datetime
from email.utils import parsedate_to_datetime
from typing import Any, Iterable

import requests
from bs4 import BeautifulSoup
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from main.cache_invalidation import request_refresh
from main.models import (
    Artist,
    ArtistAlias,
    EpisodeStatus,
    ImportIssue,
    ImportRun,
    MusicShow,
    Song,
    SourceApproval,
    SourcePage,
    Win,
    WinGap,
    normalize_key,
    normalize_text,
)
from main.results import Claim
from main.results.calendar import LAUNCH
from main.results.reconcile import HISTORY_END, reconcile, reviewed_row

MIN_YEAR = 2014
WIKIMEDIA_API = "https://en.wikipedia.org/w/api.php"
DEFAULT_TIMEOUT = 30
DEFAULT_USER_AGENT = (
    "KpopWins/0.1 (https://github.com/badmagick329/musicshowwins/issues)"
)
DEFAULT_MAX_RETRIES = 3
DEFAULT_BACKOFF_FACTOR = 1.0
# Shared historical pages contain many annual tables. These page-wide budgets
# leave room for them while bounding amplification from untrusted HTML spans.
MAX_TABLE_ROWSPAN = 1_000
MAX_TABLE_COLUMNS = 64
MAX_SOURCE_ROWS = 10_000
MAX_EXPANDED_CELLS = 250_000
MAX_EXPANSION_WORK = 500_000
# Music Core's 2016 page is not published as a dated wins table.  It is a
# known source gap, not a failed request, and is tracked separately by the
# historical reconciliation work.
KNOWN_UNAVAILABLE_SOURCE_YEARS = {("music-core", 2016)}
NO_BROADCAST_MARKERS = (
    "no broadcast",
    "no chart",
    "no winner",
    "no show",
    "winner not announced",
    "winners were not announced",
    "rebroadcast",
    "special broadcast",
    "special edition",
    "episode special",
    "no.1 special",
    "episode did not air",
    "episode did not occur",
    "not held",
    "cancelled",
    "canceled",
    "lunar new year",
    "dream concert",
    "gayo daejun",
    "summer k-pop festival",
)

# Classify a no-winner row by its label.  Specials aired without a chart;
# "not aired" labels say no episode went out; anything else (e.g. "No Chart",
# "No Winner") only says no winner was named.  Special is checked first because
# labels like "Show Special, No Chart and Winner" name both.
SPECIAL_EPISODE_MARKERS = (
    "special",
    "festival",
    "concert",
    "kcon",
    "mama",
    "gayo daejun",
    "highlight episode",
    "rebroadcast",
    "pre-record",
    "no.1",
    "no. 1",
)
NOT_AIRED_MARKERS = (
    "no broadcast",
    "no show",
    "no episode",
    "did not air",
    "did not occur",
    "not held",
    "cancelled",
    "canceled",
)

# Exact title corrections for source presentation shortcuts.  These are kept
# narrow so unrelated artists or similarly named songs are never rewritten.
CANONICAL_SONG_TITLES = {
    ("zico", "spot!"): "SPOT! (feat. JENNIE)",
    ("lee young-ji", "small girl"): "Small girl (feat. D.O.)",
    (
        "jimin",
        "smeraldo garden marching band",
    ): "Smeraldo Garden Marching Band (feat. Loco)",
    # Wikipedia lists the album; the title track is 꺾어.
    ("young tak", "gogo"): "Kkeokgeo",
    # Show pages spell one song differently; each maps to the merged title.
    ("girls' generation", "mr. mr."): "Mr.Mr.",
    ("exid", "l.i.e"): "L.I.E.",
    ("nu'est", "i’m in trouble"): "I'm in Trouble",
    ("hyuna", "how's this"): "How's This?",
    ("epik high", "love drunk"): "Lovedrunk",
    ("niel", "love killer"): "Lovekiller",
    ("niel", "lovekiller (bad girl)"): "Lovekiller",
    ("(g)i-dle", "hann"): "Hann (Alone)",
    ("oh my girl", "bungee"): "Bungee (Fall in Love)",
    ("i.o.i", "whatta man (good man)"): "Whatta Man",
    ("shinhwa", "sniper (target)"): "Sniper",
    ("nct u", "universe"): "Universe (Let's Play Ball)",
    ("enhypen", "future perfect (pass the mic)"): "Future Perfect",
    ("wayv", "frequency (korean ver.)"): "Frequency",
}

# Exact date corrections for rows a source page dates on the wrong day, keyed
# by show and the source row's key. Each needs a matching bootstrap
# `date_corrections` rule and a data migration; without this entry a later
# revision of the page would add the win again on the source date.
SOURCE_DATE_CORRECTIONS = {
    # Show Champion airs on Wednesdays. EP.289 aired 2018-10-17 (Chosun's
    # same-day win report, cited by the New Kids: The Final article); the page
    # repeats that week's Inkigayo date, October 14.
    ("show-champion", date(2018, 10, 14), "ikon", "goodbye road"): date(2018, 10, 17),
    # EP.524 aired 2024-07-03 (MBC Plus TOP5 post and the official 240703
    # encore upload); the 2024 page says July 4.
    (
        "show-champion",
        date(2024, 7, 4),
        "tws",
        normalize_key("If I'm S, Can You Be My N?"),
    ): date(2024, 7, 3),
}

# Wins a source page omits, as (date, artist, song) per show. The sync expects
# them like source rows, so they are neither reported missing nor superseded by
# the page's no-chart status. Each needs a matching bootstrap `win_additions`
# rule and a data migration.
SOURCE_OMITTED_WINS = {
    "show-champion": (
        # EP.287 aired 2018-10-03 with a chart that GOT7 won (Herald POP's
        # same-night report); the page spans September 26's "No Chart and
        # Winner" over it.
        (date(2018, 10, 3), "Got7", "Lullaby"),
    ),
}


class WikipediaError(Exception):
    """Base exception for expected source and parse failures."""


class WikipediaFetchError(WikipediaError):
    """The Action API could not provide a page or revision."""


class WikipediaParseError(WikipediaError):
    """The returned page did not contain a complete wins table."""


@dataclass(frozen=True)
class SourceSpec:
    show_slug: str
    year: int
    title: str


@dataclass(frozen=True)
class RevisionPage:
    title: str
    revision: str


@dataclass(frozen=True)
class WinCandidate:
    date: date
    artist: str
    song: str

    @property
    def key(self) -> tuple[date, str, str]:
        return (self.date, normalize_key(self.artist), normalize_key(self.song))

    def as_dict(self) -> dict[str, str]:
        return {
            "date": self.date.isoformat(),
            "artist": self.artist,
            "song": self.song,
        }


@dataclass(frozen=True)
class EpisodeCandidate:
    """A dated episode the source lists without a winner."""

    date: date
    status: str
    label: str


@dataclass(frozen=True)
class ParsedPage:
    wins: list[WinCandidate]
    episodes: list[EpisodeCandidate]


@dataclass
class PageReconciliation:
    """Counts and source records reconciled for a single page."""

    additions: int = 0
    exact_matches: int = 0
    conflicts: int = 0
    missing_legacy: int = 0
    episodes_changed: int = 0
    pending: int = 0
    addition_candidates: list[dict[str, str]] | None = None
    conflict_candidates: list[dict[str, Any]] | None = None
    missing_legacy_candidates: list[dict[str, str]] | None = None

    def __post_init__(self) -> None:
        if self.addition_candidates is None:
            self.addition_candidates = []
        if self.conflict_candidates is None:
            self.conflict_candidates = []
        if self.missing_legacy_candidates is None:
            self.missing_legacy_candidates = []

    @staticmethod
    def _sort_key(candidate: dict[str, Any]) -> tuple[str, str, str]:
        incoming = candidate.get("incoming", candidate)
        return (
            str(candidate["date"]),
            normalize_key(str(incoming["artist"])),
            normalize_key(str(incoming["song"])),
        )

    def sort_candidates(self) -> None:
        self.addition_candidates.sort(key=self._sort_key)
        self.conflict_candidates.sort(key=self._sort_key)
        self.missing_legacy_candidates.sort(key=self._sort_key)


@dataclass(frozen=True)
class PageReport:
    """Machine-readable reconciliation result for one requested page."""

    show: str
    year: int
    page_title: str
    revision: str | None = None
    status: str = "failed"
    source_rows: int = 0
    exact_matches: int = 0
    additions: int = 0
    conflicts: int = 0
    missing_legacy: int = 0
    episodes: int = 0
    episodes_changed: int = 0
    pending: int = 0
    failure: str | None = None
    addition_candidates: list[dict[str, str]] | None = None
    conflict_candidates: list[dict[str, Any]] | None = None
    missing_legacy_candidates: list[dict[str, str]] | None = None

    def __post_init__(self) -> None:
        if self.addition_candidates is None:
            object.__setattr__(self, "addition_candidates", [])
        if self.conflict_candidates is None:
            object.__setattr__(self, "conflict_candidates", [])
        if self.missing_legacy_candidates is None:
            object.__setattr__(self, "missing_legacy_candidates", [])

    def as_dict(self) -> dict[str, Any]:
        return {
            "show": self.show,
            "year": self.year,
            "page_title": self.page_title,
            "revision": self.revision,
            "status": self.status,
            "source_rows": self.source_rows,
            "exact_matches": self.exact_matches,
            "additions": self.additions,
            "conflicts": self.conflicts,
            "missing_legacy": self.missing_legacy,
            "episodes": self.episodes,
            "episodes_changed": self.episodes_changed,
            **({"pending": self.pending} if self.pending else {}),
            "failure": self.failure,
            "addition_candidates": list(self.addition_candidates),
            "conflict_candidates": list(self.conflict_candidates),
            "missing_legacy_candidates": list(self.missing_legacy_candidates),
        }


@dataclass
class ImportSummary:
    pages_processed: int = 0
    wins_added: int = 0
    conflicts_found: int = 0
    missing_legacy: int = 0
    unapproved_pages: int = 0
    failures: list[str] | None = None
    page_reports: list[PageReport] | None = None

    def __post_init__(self) -> None:
        if self.failures is None:
            self.failures = []
        if self.page_reports is None:
            self.page_reports = []

    def as_dict(self) -> dict[str, Any]:
        return {
            "pages_processed": self.pages_processed,
            "wins_added": self.wins_added,
            "conflicts_found": self.conflicts_found,
            "missing_legacy": self.missing_legacy,
            "unapproved_pages": self.unapproved_pages,
            "failures": list(self.failures),
            "pages": [report.as_dict() for report in self.page_reports],
        }


def source_title(show_slug: str, year: int) -> str:
    """Return the Wikipedia page containing a show's requested year."""

    if show_slug == "music-core":
        if year >= 2015:
            return f"List of Show! Music Core Chart winners ({year})"
        return "Show! Music Core"
    if show_slug == "inkigayo":
        return f"List of Inkigayo Chart winners ({year})"
    if show_slug == "m-countdown":
        return f"List of M Countdown Chart winners ({year})"
    if show_slug == "the-show":
        if year > 2020:
            return f"List of The Show Chart winners ({year})"
        return "The Show (South Korean TV program)"
    if show_slug == "show-champion":
        if year > 2020:
            return f"List of Show Champion Chart winners ({year})"
        return "Show Champion"
    if show_slug == "music-bank":
        return f"List of Music Bank Chart winners ({year})"
    if show_slug == "show-k-pop":
        if year < 2026:
            raise ValueError("SHOW K-POP launched in 2026")
        return f"List of Show K-Pop Chart winners ({year})"
    raise ValueError(f"Unknown music show slug: {show_slug}")


def source_specs(shows: Iterable[str], years: Iterable[int]) -> list[SourceSpec]:
    """Build deterministic show/year targets for a sync run."""

    target_years = sorted(set(years))
    return [
        SourceSpec(show_slug=slug, year=year, title=source_title(slug, year))
        for slug in sorted(set(shows))
        for year in target_years
        if slug != "show-k-pop" or year >= 2026
    ]


class WikipediaClient:
    """Small sequential client for the Wikimedia Action API."""

    def __init__(
        self,
        session: requests.Session | None = None,
        *,
        api_url: str = WIKIMEDIA_API,
        timeout: int = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_factor: float = DEFAULT_BACKOFF_FACTOR,
        sleep: Any = time.sleep,
    ) -> None:
        self.session = session or requests.Session()
        self.api_url = api_url
        self.timeout = timeout
        self.max_retries = max(0, max_retries)
        self.backoff_factor = max(0.0, backoff_factor)
        self.sleep = sleep
        self.headers = {
            "User-Agent": getattr(
                settings,
                "WIKI_AGENT",
                DEFAULT_USER_AGENT,
            )
        }

    def _retry_delay(self, attempt: int, response: Any = None) -> float:
        """Return Retry-After when supplied, otherwise exponential backoff."""

        headers = getattr(response, "headers", {}) or {}
        retry_after = headers.get("Retry-After")
        if retry_after:
            try:
                return max(0.0, float(retry_after))
            except (TypeError, ValueError):
                try:
                    retry_at = parsedate_to_datetime(str(retry_after))
                    return max(0.0, retry_at.timestamp() - time.time())
                except (TypeError, ValueError, OverflowError):
                    pass
        return self.backoff_factor * (2**attempt)

    def _wait_before_retry(self, attempt: int, response: Any = None) -> None:
        self.sleep(self._retry_delay(attempt, response))

    def _request(self, params: dict[str, Any]) -> dict[str, Any]:
        params = {
            "format": "json",
            "formatversion": "2",
            "redirects": "1",
            "maxlag": "5",
            **params,
        }
        for attempt in range(self.max_retries + 1):
            try:
                response = self.session.get(
                    self.api_url,
                    params=params,
                    headers=self.headers,
                    timeout=self.timeout,
                )
            except requests.Timeout as exc:
                if attempt < self.max_retries:
                    self._wait_before_retry(attempt)
                    continue
                raise WikipediaFetchError(str(exc)) from exc
            except requests.RequestException as exc:
                raise WikipediaFetchError(str(exc)) from exc

            status_code = getattr(response, "status_code", None)
            if status_code == 429 or (
                isinstance(status_code, int) and status_code >= 500
            ):
                if attempt < self.max_retries:
                    self._wait_before_retry(attempt, response)
                    continue
            try:
                response.raise_for_status()
                payload = response.json()
            except (requests.RequestException, ValueError) as exc:
                raise WikipediaFetchError(str(exc)) from exc
            if not isinstance(payload, dict):
                raise WikipediaFetchError("Wikimedia returned a non-object response")
            if payload.get("error"):
                error = payload["error"]
                code = error.get("code", "") if isinstance(error, dict) else ""
                if str(code).casefold() == "maxlag" and attempt < self.max_retries:
                    self._wait_before_retry(attempt, response)
                    continue
                raise WikipediaFetchError(
                    str(error.get("info", error))
                    if isinstance(error, dict)
                    else str(error)
                )
            return payload
        raise WikipediaFetchError("Wikimedia request failed after retries")

    def latest_revision(self, title: str) -> RevisionPage:
        payload = self._request(
            {
                "action": "query",
                "prop": "revisions",
                "titles": title,
                "rvprop": "ids",
                "rvlimit": "1",
            }
        )
        pages = payload.get("query", {}).get("pages", [])
        if not pages:
            raise WikipediaFetchError(f"Wikipedia page not found: {title}")
        page = pages[0]
        if page.get("missing") or not page.get("revisions"):
            raise WikipediaFetchError(f"Wikipedia page not found: {title}")
        revision = page["revisions"][0].get("revid")
        if revision is None:
            raise WikipediaFetchError(f"No revision found for Wikipedia page: {title}")
        return RevisionPage(title=page.get("title", title), revision=str(revision))

    def html_for_revision(self, page: RevisionPage) -> str:
        payload = self._request(
            {
                "action": "parse",
                "oldid": page.revision,
                "prop": "text|revid",
            }
        )
        parsed = payload.get("parse")
        if not isinstance(parsed, dict):
            raise WikipediaFetchError(f"No parsed HTML returned for {page.title}")
        text = parsed.get("text", "")
        if isinstance(text, dict):
            text = text.get("*", "")
        if not isinstance(text, str) or not text.strip():
            raise WikipediaFetchError(f"Empty parsed HTML returned for {page.title}")
        return text


def _clean_cell(value: str) -> str:
    value = re.sub(r"\[[^\]]*\]", "", value)
    value = value.replace("†", "").replace("‡", "")
    return normalize_text(value)


def _label(value: str) -> str:
    compact = re.sub(r"[^a-z]", "", _clean_cell(value).casefold())
    if compact.startswith("date"):
        return "date"
    if compact.startswith("artist"):
        return "artist"
    if compact.startswith("song"):
        return "song"
    return ""


def _span_value(cell: Any) -> tuple[str, int, int]:
    def span(name: str, maximum: int) -> int:
        raw = str(cell.get(name, "1")).strip()
        # Check length before int(): even parsing an attacker-sized integer is
        # unnecessary work, and Python may reject it outside our error contract.
        if len(raw) > len(str(maximum)):
            raise WikipediaParseError(f"Table {name} exceeds limit {maximum}")
        if not re.fullmatch(r"[0-9]+", raw):
            raise WikipediaParseError(
                f"Invalid table {name}: expected a positive integer"
            )
        value = int(raw)
        if not 1 <= value <= maximum:
            raise WikipediaParseError(f"Table {name} must be between 1 and {maximum}")
        return value

    rowspan = span("rowspan", MAX_TABLE_ROWSPAN)
    colspan = span("colspan", MAX_TABLE_COLUMNS)
    return _clean_cell(cell.get_text(" ", strip=True)), rowspan, colspan


@dataclass
class _ExpansionBudget:
    rows: int = 0
    cells: int = 0
    work: int = 0

    def reserve_work(self, count: int) -> None:
        if self.work + count > MAX_EXPANSION_WORK:
            raise WikipediaParseError(
                f"Table expansion work exceeds page limit {MAX_EXPANSION_WORK}"
            )
        self.work += count


def _expanded_rows(table: Any, budget: _ExpansionBudget) -> list[list[str]]:
    """Expand HTML row/column spans into rectangular text rows."""

    rows: list[list[str]] = []
    active: dict[int, tuple[str, int]] = {}
    # Bound the temporary BeautifulSoup result lists too, not only output rows.
    for tr in table.find_all("tr", limit=MAX_SOURCE_ROWS - budget.rows + 1):
        if budget.rows >= MAX_SOURCE_ROWS:
            raise WikipediaParseError(f"Table rows exceed page limit {MAX_SOURCE_ROWS}")
        budget.rows += 1
        budget.reserve_work(1 + len(active))
        current: dict[int, str] = {
            column: value for column, (value, _) in active.items()
        }
        next_active: dict[int, tuple[str, int]] = {
            column: (value, remaining - 1)
            for column, (value, remaining) in active.items()
            if remaining > 1
        }
        column = 0
        for cell in tr.find_all(
            ["th", "td"], recursive=False, limit=MAX_TABLE_COLUMNS + 1
        ):
            while column in current:
                column += 1
            value, rowspan, colspan = _span_value(cell)
            if column + colspan > MAX_TABLE_COLUMNS:
                raise WikipediaParseError(
                    f"Table columns exceed limit {MAX_TABLE_COLUMNS}"
                )
            if any(index in current for index in range(column, column + colspan)):
                raise WikipediaParseError("Table contains overlapping cell spans")
            # Reserve the full declared area before creating active spans. A
            # short table cannot hide excessive work in long-lived rowspans.
            budget.reserve_work(rowspan * colspan)
            for offset in range(colspan):
                current[column + offset] = value
                if rowspan > 1:
                    next_active[column + offset] = (value, rowspan - 1)
            column += colspan
        if current:
            max_column = max(current)
            width = max_column + 1
            if budget.cells + width > MAX_EXPANDED_CELLS:
                raise WikipediaParseError(
                    f"Expanded table cells exceed page limit {MAX_EXPANDED_CELLS}"
                )
            budget.cells += width
            budget.reserve_work(width)
            rows.append([current.get(index, "") for index in range(max_column + 1)])
        active = next_active
    return rows


def _parse_date(value: str, year: int) -> date | None:
    value = _clean_cell(value).replace("–", "-").replace("—", "-")
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d", "%Y.%m.%d"):
        try:
            return naive_datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    for fmt in ("%B %d", "%b %d"):
        try:
            return naive_datetime.strptime(f"{value}, {year}", f"{fmt}, %Y").date()
        except ValueError:
            pass
    return None


def _is_no_broadcast(values: Iterable[str]) -> bool:
    text = " ".join(_clean_cell(value).casefold() for value in values)
    return any(marker in text for marker in NO_BROADCAST_MARKERS)


def _episode_status(label: str) -> str:
    text = label.casefold()
    if any(marker in text for marker in SPECIAL_EPISODE_MARKERS):
        return EpisodeStatus.Status.SPECIAL
    if any(marker in text for marker in NOT_AIRED_MARKERS):
        return EpisodeStatus.Status.NOT_AIRED
    return EpisodeStatus.Status.NO_WINNER


def _header_positions(rows: list[list[str]]) -> tuple[int, dict[str, int]] | None:
    for header_index, row in enumerate(rows):
        positions: dict[str, int] = {}
        for index, value in enumerate(row):
            field = _label(value)
            if field and field not in positions:
                positions[field] = index
        if set(positions) == {"date", "artist", "song"}:
            return header_index, positions
    return None


def _years_in_text(value: str) -> set[int]:
    return {int(match) for match in re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", value)}


def _table_scope_years(table: Any, requested_year: int | None = None) -> set[int]:
    """Find the nearest year-bearing section heading, caption, or table id."""

    heading_years: set[int] | None = None
    for heading in table.find_all_previous(["h2", "h3", "h4"]):
        years = _years_in_text(heading.get_text(" ", strip=True))
        if years:
            heading_years = years
            break

    caption = table.find("caption")
    caption_years: set[int] = set()
    if caption is not None:
        caption_years = _years_in_text(caption.get_text(" ", strip=True))
    id_years = _years_in_text(str(table.get("id", "")))

    if requested_year is not None:
        for years in (heading_years, caption_years, id_years):
            if years and requested_year in years:
                return years
    if heading_years:
        return heading_years
    if caption_years:
        return caption_years
    return id_years


SONG_QUOTE_PAIRS = {
    '"': '"',
    "'": "'",
    "“": "”",
    "‘": "’",
}


def _strip_song_quotes(value: str) -> str:
    value = normalize_text(value)
    if len(value) >= 2 and SONG_QUOTE_PAIRS.get(value[0]) == value[-1]:
        return normalize_text(value[1:-1])
    return value


def _strip_song_presentation_suffix(value: str) -> str:
    """Remove the known Show Champion Korean-version presentation suffix."""

    return re.sub(r"\s+\(Korean ver\.\)$", "", normalize_text(value))


def _normalize_known_source_song(artist: str, value: str) -> str:
    """Normalize only documented presentation artifacts from source tables."""

    artist = normalize_text(artist)
    value = normalize_text(value)

    # The current table has a quoted title followed by an uppercase Korean
    # version marker. Preserve the marker; remove only the presentation quotes.
    if artist == "WayV":
        value = re.sub(
            r'^["“]\s*(Frequency)\s*["”](\s+\(Korean Ver\.\))$',
            r"\1\2",
            value,
        )

    # Music Core renders this one title with quotes and spaces inside the
    # parenthetical descriptor.
    if artist == "Aespa" and re.fullmatch(
        r'["“]\s*Up\s*["”]\s*\(\s*Karina\s+solo\s*\)',
        value,
        flags=re.IGNORECASE,
    ):
        return "Up (Karina solo)"

    value = _strip_song_presentation_suffix(value)
    value = _strip_song_quotes(value)

    # These are the two known rows with an unmatched leading quote. Keep this
    # list exact so a legitimate apostrophe in another title is untouched.
    without_leading_quote = re.sub(r'^["“]\s*', "", value)
    if without_leading_quote.casefold() in {"god of music", "shall we?"}:
        value = without_leading_quote
    return normalize_text(value)


def _normalize_known_source_credit(artist: str, song: str) -> tuple[str, str]:
    """Apply exact song-scoped credit corrections documented by reconciliation."""

    if normalize_key(artist) == "psy" and normalize_key(song) == "that that":
        return "Psy feat. Suga", song
    return artist, song


def _episode_candidate(
    values: list[str], positions: dict[str, int], year: int
) -> EpisodeCandidate | None:
    """Keep a no-winner row only when it names one date inside the page's year."""

    if len(values) <= positions["date"]:
        return None
    parsed_date = _parse_date(values[positions["date"]], year)
    if parsed_date is None or parsed_date.year != year:
        return None
    label = " ".join(
        dict.fromkeys(
            cleaned
            for index, value in enumerate(values)
            if index != positions["date"] and (cleaned := _clean_cell(value))
        )
    )[: EpisodeStatus.LABEL_MAX_LENGTH]
    return EpisodeCandidate(parsed_date, _episode_status(label), label)


def _candidate_rows(
    rows: list[list[str]], year: int
) -> tuple[list[WinCandidate], list[EpisodeCandidate]]:
    header = _header_positions(rows)
    if header is None:
        raise WikipediaParseError("No complete Date/Artist/Song table found")
    header_index, positions = header

    candidates: list[WinCandidate] = []
    episodes: list[EpisodeCandidate] = []
    for values in rows[header_index + 1 :]:
        if sum(bool(_clean_cell(value)) for value in values) == 0:
            continue
        if sum(_label(value) in {"date", "artist", "song"} for value in values) >= 2:
            continue
        if _is_no_broadcast(values):
            episode = _episode_candidate(values, positions, year)
            if episode is not None:
                episodes.append(episode)
            continue
        largest = max(positions.values())
        if len(values) <= largest:
            raise WikipediaParseError("Malformed wins row has too few columns")
        raw_date = values[positions["date"]]
        raw_artist = values[positions["artist"]]
        raw_song = values[positions["song"]]
        if not any(
            (_clean_cell(raw_date), _clean_cell(raw_artist), _clean_cell(raw_song))
        ):
            continue
        parsed_date = _parse_date(raw_date, year)
        artist = _clean_cell(raw_artist)
        song = _normalize_known_source_song(artist, _clean_cell(raw_song))
        artist, song = _normalize_known_source_credit(artist, song)
        if parsed_date is None:
            raise WikipediaParseError(f"Invalid date in wins row: {raw_date!r}")
        if parsed_date.year != year:
            raise WikipediaParseError(
                f"Source page contains a date outside {year}: {parsed_date.isoformat()}"
            )
        if not artist or not song:
            raise WikipediaParseError("Wins row has an empty artist or song")
        candidates.append(WinCandidate(parsed_date, artist, song))

    if not candidates:
        raise WikipediaParseError("Wins table contains no valid wins")
    return candidates, episodes


def parse_wikipedia_html(html: str, year: int) -> ParsedPage:
    """Parse and validate the complete Date/Artist/Song source page."""

    if year < MIN_YEAR:
        raise WikipediaParseError(f"Years before {MIN_YEAR} are not supported")
    soup = BeautifulSoup(html, "lxml")
    tables = soup.find_all("table")
    if not tables:
        raise WikipediaParseError("Wikipedia page contains no tables")
    identified = []
    budget = _ExpansionBudget()
    for table in tables:
        rows = _expanded_rows(table, budget)
        if _header_positions(rows) is not None:
            identified.append((rows, _table_scope_years(table, year)))
    if not identified:
        raise WikipediaParseError("No complete Date/Artist/Song table found")

    scoped = [(rows, scopes) for rows, scopes in identified if scopes]
    if scoped:
        selected = [(rows, scopes) for rows, scopes in scoped if year in scopes]
        if not selected:
            raise WikipediaParseError(f"No wins table scoped to {year}")
    else:
        selected = identified

    candidates: list[WinCandidate] = []
    episode_rows: list[EpisodeCandidate] = []
    for rows, _ in selected:
        table_wins, table_episodes = _candidate_rows(rows, year)
        candidates.extend(table_wins)
        episode_rows.extend(table_episodes)
    keys = [candidate.key for candidate in candidates]
    if len(keys) != len(set(keys)):
        raise WikipediaParseError("Source page contains duplicate wins")
    date_counts: dict[date, int] = {}
    for candidate in candidates:
        date_counts[candidate.date] = date_counts.get(candidate.date, 0) + 1
    duplicate_dates = sorted(
        candidate_date for candidate_date, count in date_counts.items() if count > 1
    )
    if duplicate_dates:
        dates = ", ".join(
            candidate_date.isoformat() for candidate_date in duplicate_dates
        )
        raise WikipediaParseError(
            f"Source page contains multiple wins for date(s): {dates}"
        )
    # A winner on the same date wins (e.g. a special placeholder above the
    # rowspan winner); repeated rows for one date keep the first label.
    episodes: dict[date, EpisodeCandidate] = {}
    for episode in episode_rows:
        if episode.date not in date_counts:
            episodes.setdefault(episode.date, episode)
    return ParsedPage(candidates, sorted(episodes.values(), key=lambda e: e.date))


def _corrected_dates(
    show_slug: str, candidates: list[WinCandidate]
) -> list[WinCandidate]:
    return [
        WinCandidate(
            SOURCE_DATE_CORRECTIONS.get((show_slug, *candidate.key), candidate.date),
            candidate.artist,
            candidate.song,
        )
        for candidate in candidates
    ]


def _with_omitted_wins(
    show_slug: str, year: int, candidates: list[WinCandidate]
) -> list[WinCandidate]:
    keys = {candidate.key for candidate in candidates}
    omitted = [
        WinCandidate(*row)
        for row in SOURCE_OMITTED_WINS.get(show_slug, ())
        if row[0].year == year
    ]
    return candidates + [row for row in omitted if row.key not in keys]


def _year_bounds(year: int) -> tuple[date, date]:
    return date(year, 1, 1), date(year + 1, 1, 1) - timedelta(days=1)


class WikipediaImporter:
    """Apply validated Wikipedia pages to the domain models."""

    def __init__(self, client: WikipediaClient | None = None) -> None:
        self.client = client or WikipediaClient()

    @staticmethod
    def _canonical_candidate(candidate: WinCandidate) -> WinCandidate:
        title = CANONICAL_SONG_TITLES.get(
            (normalize_key(candidate.artist), normalize_key(candidate.song))
        )
        if title is None or title == candidate.song:
            return candidate
        return WinCandidate(candidate.date, candidate.artist, title)

    @staticmethod
    def _artist_reference(name: str) -> tuple[Artist | None, str]:
        key = normalize_key(name)
        alias = (
            ArtistAlias.objects.select_related("artist")
            .filter(normalized_name=key)
            .first()
        )
        if alias:
            return alias.artist, alias.artist.identity_key
        artist = Artist.objects.filter(identity_key=key).first()
        return artist, key

    @staticmethod
    def _existing_wins(show: MusicShow, year: int) -> list[Win]:
        start, end = _year_bounds(year)
        return list(
            Win.objects.filter(show=show, date__range=(start, end)).select_related(
                "song__artist"
            )
        )

    @staticmethod
    def _source_is_approved(show: MusicShow, year: int) -> bool:
        approval = SourceApproval.objects.filter(show=show, year=year).first()
        return bool(approval and approval.approved)

    @staticmethod
    def _issue(
        run: ImportRun | None,
        issue_type: str,
        *,
        source_page: SourcePage | None = None,
        candidate: dict[str, Any] | None = None,
        notes: str = "",
    ) -> None:
        candidate = candidate or {}
        if run is not None:
            for issue in ImportIssue.objects.filter(
                source_page=source_page,
                issue_type=issue_type,
                resolution=ImportIssue.Resolution.OPEN,
            ):
                if issue.candidate == candidate:
                    return
            ImportIssue.objects.create(
                import_run=run,
                source_page=source_page,
                issue_type=issue_type,
                candidate=candidate,
                notes=notes,
            )

    @staticmethod
    def _existing_candidate(win: Win) -> dict[str, str]:
        return {"artist": win.song.artist.name, "song": win.song.title}

    @classmethod
    def _conflict_candidate(
        cls, candidate: WinCandidate, existing: list[Win]
    ) -> dict[str, Any]:
        return {
            "date": candidate.date.isoformat(),
            "incoming": {"artist": candidate.artist, "song": candidate.song},
            "existing": sorted(
                (cls._existing_candidate(win) for win in existing),
                key=lambda value: (
                    normalize_key(value["artist"]),
                    normalize_key(value["song"]),
                ),
            ),
        }

    def _apply_page(
        self,
        show: MusicShow,
        spec: SourceSpec,
        page: RevisionPage,
        candidates: list[WinCandidate],
        episodes: list[EpisodeCandidate],
        run: ImportRun,
        reviewed: bool,
    ) -> PageReconciliation:
        result = PageReconciliation()
        with transaction.atomic():
            MusicShow.objects.select_for_update().get(pk=show.pk)
            source, _ = SourcePage.objects.select_for_update().get_or_create(
                show=show,
                year=spec.year,
                defaults={"page_title": page.title},
            )
            source.page_title = page.title
            source.latest_revision = page.revision
            source.last_synced_at = timezone.now()
            source.save(
                update_fields=("page_title", "latest_revision", "last_synced_at")
            )

            existing = self._existing_wins(show, spec.year)
            monitored = set(
                WinGap.objects.filter(show=show, date__year=spec.year).values_list(
                    "date", flat=True
                )
            )
            expected: set[tuple[date, str, str]] = set()
            for source_candidate in candidates:
                candidate = self._canonical_candidate(source_candidate)
                artist, identity = self._artist_reference(candidate.artist)
                title_key = normalize_key(candidate.song)
                expected.add((candidate.date, identity, title_key))
                song = (
                    Song.objects.filter(
                        artist=artist, normalized_title=title_key
                    ).first()
                    if artist
                    else None
                )
                exact = (
                    Win.objects.filter(
                        show=show, date=candidate.date, song=song
                    ).first()
                    if song
                    else None
                )
                conflicts = Win.objects.filter(show=show, date=candidate.date)
                historical = reviewed_row(show, candidate) and (
                    show.slug == "show-k-pop" or reviewed
                )
                if (
                    not exact
                    or candidate.date in monitored
                    or candidate.date > HISTORY_END
                ):
                    decision = reconcile(
                        show,
                        candidate.date,
                        [
                            Claim(
                                publisher="Wikipedia",
                                kind="wikipedia",
                                url=f"https://en.wikipedia.org/w/index.php?oldid={page.revision}",
                                revision=page.revision,
                                artist=candidate.artist,
                                song=candidate.song,
                            )
                        ],
                        source=source,
                        history=historical,
                        actor="Wikipedia",
                    )
                    if (
                        not exact
                        and decision.win_id
                        and not any(w.date == candidate.date for w in existing)
                    ):
                        result.additions += 1
                        result.addition_candidates.append(candidate.as_dict())
                        continue
                    if not exact and not decision.win_id:
                        result.pending += 1
                        continue
                if song:
                    conflicts = conflicts.exclude(song=song)
                if conflicts.exists():
                    self._issue(
                        run,
                        ImportIssue.IssueType.CONFLICT,
                        source_page=source,
                        candidate={"show": spec.show_slug, **candidate.as_dict()},
                        notes=(
                            "Wikipedia winner differs from an existing winner "
                            "on this date."
                        ),
                    )
                    result.conflicts += 1
                    result.conflict_candidates.append(
                        self._conflict_candidate(
                            candidate,
                            [win for win in existing if win.date == candidate.date],
                        )
                    )
                    continue
                if exact:
                    result.exact_matches += 1
                    if (
                        exact.source_page_id != source.pk
                        or exact.source_revision != page.revision
                    ):
                        if exact.source_type != Win.SourceType.VERIFIED:
                            exact.source_type = Win.SourceType.WIKIPEDIA
                        exact.source_page = source
                        exact.source_revision = page.revision
                        exact.save(
                            update_fields=(
                                "source_type",
                                "source_page",
                                "source_revision",
                            )
                        )
                    continue

            for win in existing:
                key = (
                    win.date,
                    win.song.artist.identity_key,
                    win.song.normalized_title,
                )
                if key not in expected:
                    if (
                        win.source_type == Win.SourceType.VERIFIED
                        and not win.source_page_id
                    ):
                        result.pending += 1
                        continue
                    result.missing_legacy += 1
                    result.missing_legacy_candidates.append(
                        {
                            "date": win.date.isoformat(),
                            "artist": win.song.artist.name,
                            "song": win.song.title,
                        }
                    )
                    self._issue(
                        run,
                        ImportIssue.IssueType.MISSING_WIN,
                        source_page=source,
                        candidate={
                            "show": spec.show_slug,
                            "date": win.date.isoformat(),
                            "artist": win.song.artist.name,
                            "song": win.song.title,
                        },
                        notes=(
                            "Existing historical win was not present in the source "
                            "page; it was retained."
                        ),
                    )
            result.episodes_changed = self._apply_episodes(
                show, source, page, episodes, reviewed
            )
            if result.additions or result.episodes_changed:
                request_refresh()
        result.sort_candidates()
        return result

    @staticmethod
    def _apply_episodes(
        show: MusicShow,
        source: SourcePage,
        page: RevisionPage,
        episodes: list[EpisodeCandidate],
        reviewed: bool,
    ) -> int:
        """Record no-winner episodes; statuses missing from the source are kept."""

        won = set(
            Win.objects.filter(
                show=show, date__in=[episode.date for episode in episodes]
            ).values_list("date", flat=True)
        )
        existing = {
            status.date: status
            for status in EpisodeStatus.objects.filter(
                show=show, date__in=[episode.date for episode in episodes]
            )
        }
        changed = 0
        for episode in episodes:
            current = existing.get(episode.date)
            if current and current.status == episode.status:
                continue
            historical = (
                reviewed and episode.date <= HISTORY_END and (show.slug != "show-k-pop")
            )
            if historical and episode.date in won:
                continue
            decision = reconcile(
                show,
                episode.date,
                [
                    Claim(
                        publisher="Wikipedia",
                        kind="wikipedia",
                        url=f"https://en.wikipedia.org/w/index.php?oldid={page.revision}",
                        revision=page.revision,
                        outcome=episode.status,
                    )
                ],
                source=source,
                actor="Wikipedia",
                history=historical,
                reason=episode.label,
            )
            if decision.state == "resolved" and decision.reason == episode.status:
                changed += 1
        return changed

    def _dry_run_page(
        self,
        show: MusicShow,
        spec: SourceSpec,
        candidates: list[WinCandidate],
    ) -> PageReconciliation:
        existing = self._existing_wins(show, spec.year)
        existing_map = {
            (win.date, win.song.artist.identity_key, win.song.normalized_title): win
            for win in existing
        }
        candidate_keys: set[tuple[date, str, str]] = set()
        result = PageReconciliation()
        for source_candidate in candidates:
            candidate = self._canonical_candidate(source_candidate)
            _, identity = self._artist_reference(candidate.artist)
            key = (candidate.date, identity, normalize_key(candidate.song))
            candidate_keys.add(key)
            if key in existing_map:
                result.exact_matches += 1
                continue
            existing_same_date = [win for win in existing if win.date == candidate.date]
            if existing_same_date:
                result.conflicts += 1
                result.conflict_candidates.append(
                    self._conflict_candidate(candidate, existing_same_date)
                )
            elif not reviewed_row(show, candidate):
                result.pending += 1
            else:
                result.additions += 1
                result.addition_candidates.append(candidate.as_dict())
        for win in existing:
            key = (
                win.date,
                win.song.artist.identity_key,
                win.song.normalized_title,
            )
            if key not in candidate_keys:
                if (
                    win.source_type == Win.SourceType.VERIFIED
                    and not win.source_page_id
                ):
                    result.pending += 1
                    continue
                result.missing_legacy += 1
                result.missing_legacy_candidates.append(
                    {
                        "date": win.date.isoformat(),
                        "artist": win.song.artist.name,
                        "song": win.song.title,
                    }
                )
        result.sort_candidates()
        return result

    def sync(
        self,
        *,
        shows: Iterable[str],
        years: Iterable[int],
        dry_run: bool = False,
        reviewed_revision: str = "",
    ) -> ImportSummary:
        shows = list(shows)
        years = list(years)
        if any(year < MIN_YEAR for year in years):
            raise ValueError(f"Years before {MIN_YEAR} are not supported")
        specs = source_specs(shows, years)
        show_map = {
            show.slug: show
            for show in MusicShow.objects.filter(
                slug__in={spec.show_slug for spec in specs}
            )
        }
        missing = sorted({spec.show_slug for spec in specs} - set(show_map))
        if missing:
            raise ValueError(f"Unknown music show slug(s): {', '.join(missing)}")

        run = None
        if not dry_run:
            run = ImportRun.objects.create(
                requested_shows=sorted(set(shows)), requested_years=sorted(set(years))
            )
        summary = ImportSummary()
        try:
            for spec in specs:
                show = show_map[spec.show_slug]
                if (spec.show_slug, spec.year) in KNOWN_UNAVAILABLE_SOURCE_YEARS:
                    summary.pages_processed += 1
                    summary.page_reports.append(
                        PageReport(
                            show=spec.show_slug,
                            year=spec.year,
                            page_title=spec.title,
                            status="unavailable",
                        )
                    )
                    continue
                source = SourcePage.objects.filter(show=show, year=spec.year).first()
                approved = self._source_is_approved(show, spec.year)
                try:
                    revision_page = self.client.latest_revision(spec.title)
                    if (
                        reviewed_revision
                        and revision_page.revision != reviewed_revision
                    ):
                        raise WikipediaParseError("Revision changed since page review")
                    if (
                        not dry_run
                        and approved
                        and source
                        and not reviewed_revision
                        and source.latest_revision == revision_page.revision
                    ):
                        summary.pages_processed += 1
                        summary.page_reports.append(
                            PageReport(
                                show=spec.show_slug,
                                year=spec.year,
                                page_title=revision_page.title,
                                revision=revision_page.revision,
                                status="unchanged",
                            )
                        )
                        continue
                    html = self.client.html_for_revision(revision_page)
                    parsed = parse_wikipedia_html(html, spec.year)
                    if show.slug == "show-k-pop" and any(
                        row.date < LAUNCH for row in (*parsed.wins, *parsed.episodes)
                    ):
                        raise WikipediaParseError("SHOW K-POP date before its launch")
                    candidates = _with_omitted_wins(
                        spec.show_slug,
                        spec.year,
                        _corrected_dates(spec.show_slug, parsed.wins),
                    )
                    if dry_run or not approved:
                        reconciliation = self._dry_run_page(show, spec, candidates)
                        if reviewed_revision and show.slug != "show-k-pop":
                            existing = dict(
                                EpisodeStatus.objects.filter(
                                    show=show, date__year=spec.year
                                ).values_list("date", "status")
                            )
                            won = {w.date for w in candidates}
                            won.update(
                                Win.objects.filter(
                                    show=show, date__year=spec.year
                                ).values_list("date", flat=True)
                            )
                            reconciliation.episodes_changed = sum(
                                e.date <= HISTORY_END
                                and e.date not in won
                                and existing.get(e.date) != e.status
                                for e in parsed.episodes
                            )
                        unapproved = not approved
                        if unapproved:
                            summary.unapproved_pages += 1
                        if dry_run:
                            summary.wins_added += reconciliation.additions
                        summary.conflicts_found += reconciliation.conflicts
                        summary.missing_legacy += reconciliation.missing_legacy
                        summary.page_reports.append(
                            PageReport(
                                show=spec.show_slug,
                                year=spec.year,
                                page_title=revision_page.title,
                                revision=revision_page.revision,
                                status="unapproved" if unapproved else "processed",
                                source_rows=len(candidates),
                                episodes=len(parsed.episodes),
                                episodes_changed=reconciliation.episodes_changed,
                                pending=reconciliation.pending,
                                exact_matches=reconciliation.exact_matches,
                                additions=reconciliation.additions,
                                conflicts=reconciliation.conflicts,
                                missing_legacy=reconciliation.missing_legacy,
                                addition_candidates=reconciliation.addition_candidates,
                                conflict_candidates=reconciliation.conflict_candidates,
                                missing_legacy_candidates=(
                                    reconciliation.missing_legacy_candidates
                                ),
                            )
                        )
                        summary.pages_processed += 1
                        continue
                    assert run is not None
                    reconciliation = self._apply_page(
                        show,
                        spec,
                        revision_page,
                        candidates,
                        parsed.episodes,
                        run,
                        bool(reviewed_revision),
                    )
                    summary.wins_added += reconciliation.additions
                    summary.conflicts_found += reconciliation.conflicts
                    summary.missing_legacy += reconciliation.missing_legacy
                    summary.page_reports.append(
                        PageReport(
                            show=spec.show_slug,
                            year=spec.year,
                            page_title=revision_page.title,
                            revision=revision_page.revision,
                            status="processed",
                            source_rows=len(candidates),
                            episodes=len(parsed.episodes),
                            episodes_changed=reconciliation.episodes_changed,
                            pending=reconciliation.pending,
                            exact_matches=reconciliation.exact_matches,
                            additions=reconciliation.additions,
                            conflicts=reconciliation.conflicts,
                            missing_legacy=reconciliation.missing_legacy,
                            addition_candidates=reconciliation.addition_candidates,
                            conflict_candidates=reconciliation.conflict_candidates,
                            missing_legacy_candidates=(
                                reconciliation.missing_legacy_candidates
                            ),
                        )
                    )
                    summary.pages_processed += 1
                except (WikipediaError, ValueError, ValidationError) as exc:
                    detail = f"{spec.show_slug}/{spec.year}: {exc}"
                    summary.failures.append(detail)
                    summary.page_reports.append(
                        PageReport(
                            show=spec.show_slug,
                            year=spec.year,
                            page_title=spec.title,
                            status="failed",
                            failure=str(exc),
                        )
                    )
                    if run is not None:
                        if approved:
                            self._issue(
                                run,
                                ImportIssue.IssueType.INVALID_SOURCE
                                if isinstance(exc, WikipediaParseError)
                                else ImportIssue.IssueType.FETCH_ERROR,
                                candidate={
                                    "show": spec.show_slug,
                                    "year": spec.year,
                                    "page_title": spec.title,
                                },
                                notes=str(exc),
                            )
            if run is not None:
                run.pages_processed = summary.pages_processed
                run.wins_added = summary.wins_added
                run.conflicts_found = summary.conflicts_found
                run.status = (
                    ImportRun.Status.FAILED
                    if summary.failures
                    else ImportRun.Status.COMPLETED
                )
                run.failure_summary = "\n".join(summary.failures)
                run.finished_at = timezone.now()
                run.save(
                    update_fields=(
                        "pages_processed",
                        "wins_added",
                        "conflicts_found",
                        "status",
                        "failure_summary",
                        "finished_at",
                    )
                )
            return summary
        except Exception:
            if run is not None:
                run.status = ImportRun.Status.FAILED
                run.finished_at = timezone.now()
                run.failure_summary = "Unexpected importer failure"
                run.save(update_fields=("status", "finished_at", "failure_summary"))
            raise
