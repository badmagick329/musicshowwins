import json
from dataclasses import replace
from datetime import UTC, date, datetime
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError
from restapi.tests.client import CatalogueClient

from main.cache_invalidation import CacheInvalidationUnavailable
from main.models import (
    ArchiveRefresh,
    Artist,
    ArtistAlias,
    EpisodeStatus,
    MusicShow,
    ResultDecision,
    ResultEvidence,
    Song,
    SourceApproval,
    Win,
    WinGap,
)
from main.results import Claim
from main.results.calendar import KST, WINDOWS
from main.wikipedia import RevisionPage

pytestmark = pytest.mark.django_db

SAT = date(2026, 12, 12)
FIRST = Claim(
    kind="report",
    publisher="Soompi",
    origin="broadcast",
    url="https://www.soompi.com/article/1896637wpp/recap",
    artist="ILLIT",
    song="You're Under Arrest",
)
SECOND = replace(
    FIRST,
    publisher="Sports Kyunghyang",
    origin="label",
    url="https://sports.khan.co.kr/article/202612130905003",
)
OFFICIAL = replace(
    FIRST,
    kind="official",
    origin="mbc",
    publisher="MBC",
    url="https://program.imbc.com/BBS/musiccore?bbs_id=chart_ranking",
)


@pytest.fixture
def archive(settings, monkeypatch):
    settings.RESULT_CUTOVER = "2026-12-12"
    show = MusicShow.objects.create(slug="music-core", name="Show! Music Core")
    artist = Artist.objects.create(name="Illit")
    ArtistAlias.objects.create(alias="아일릿", artist=artist)
    Song.objects.create(artist=artist, title=FIRST.song)
    monkeypatch.setattr(
        "django.utils.timezone.now", lambda: datetime(2026, 12, 13, 17, tzinfo=UTC)
    )
    return show


def replay(*claims, dry=False, **extra):
    out = StringIO()
    with patch(
        "main.management.commands.collect_results.collect",
        return_value=(claims, {"source": "ok" if claims else "network failure"}),
    ):
        call_command(
            "collect_results",
            "--show",
            "music-core",
            "--date",
            str(SAT),
            dry_run=dry,
            stdout=out,
            **extra,
        )
    return json.loads(out.getvalue().splitlines()[0])


def public(path="wins"):
    return (
        CatalogueClient()
        .get("/api/v1/" + path, {"date_from": str(SAT), "date_to": str(SAT)})
        .json()["results"]
    )


def test_late_evidence_and_recurrence(archive):
    assert replay(FIRST, SECOND, dry=True)["state"] == "resolved"
    assert not any(
        m.objects.exists()
        for m in (Win, WinGap, ResultEvidence, ResultDecision, ArchiveRefresh)
    )
    assert replay(SECOND)["state"] == "open"
    gap = WinGap.objects.get()
    assert gap.delivery_pending and not public()
    assert public("episodes")[0]["status"] == "under_review"
    replay(replace(FIRST, origin=""))
    replay(
        replace(
            FIRST,
            kind="reddit",
            publisher="Reddit",
            url="https://www.reddit.com/r/kpop/comments/example/",
        )
    )
    assert not public()
    replay(FIRST)
    [row] = public()
    assert row["song"]["title"] == FIRST.song
    assert row["review_status"] == "verified" and "sources" not in row
    assert FIRST.url not in json.dumps(row) and SECOND.url not in json.dumps(row)
    reports = gap.evidence.filter(current=True, kind="report")
    assert set(reports.values_list("url", flat=True)) == {FIRST.url, SECOND.url}
    assert not public("episodes")
    gap.refresh_from_db()
    version = gap.version
    replay(FIRST, SECOND)
    assert WinGap.objects.get().version == version
    replay(replace(FIRST, outcome="withdrawn"))
    [retained] = public()
    assert retained["id"] == row["id"] and retained["review_status"] == "under_review"
    assert WinGap.objects.get().pk == gap.pk
    assert ResultEvidence.objects.filter(current=False).exists()


def test_alias_official_and_rollback_then_cache_recovery(archive):
    claim = replace(OFFICIAL, artist="아일릿")
    with (
        patch.object(ResultDecision.objects, "create", side_effect=IntegrityError),
        pytest.raises(IntegrityError),
    ):
        replay(claim)
    assert not WinGap.objects.exists() and not public()
    with (
        patch(
            "main.cache_invalidation.invalidate_public_archive_cache",
            side_effect=CacheInvalidationUnavailable("offline"),
        ),
        pytest.raises(CommandError, match="offline"),
    ):
        replay(claim)
    original = Win.objects.get().pk
    assert ArchiveRefresh.objects.exists()
    with patch("main.cache_invalidation.invalidate_public_archive_cache") as callback:
        replay(claim)
        replay(claim)
        callback.assert_called_once()
    assert not ArchiveRefresh.objects.exists()
    assert Win.objects.get().pk == original
    assert [row["id"] for row in public()] == [original]


@pytest.mark.parametrize(
    "other",
    [
        replace(OFFICIAL, song="Another", url=OFFICIAL.url + "&page=2"),
        replace(SECOND, outcome="cancelled", artist="", song=""),
        replace(SECOND, song="Youre Under Arrest"),
    ],
)
def test_conflict_held_before_any_publication(archive, other):
    assert replay(OFFICIAL, other)["state"] == "open"
    assert not public() and not EpisodeStatus.objects.exists()
    assert Song.objects.count() == 1


def test_one_soompi_report_publishes_a_catalogue_song(archive):
    assert replay(replace(FIRST, online_only=True))["reason"] == "winner"
    [row] = public()
    assert row["song"]["title"] == FIRST.song
    assert row["review_status"] == "verified" and row["online_only"]


@pytest.mark.parametrize(
    ("claims", "reason"),
    [
        ([replace(FIRST, artist="Unknown")], "unmatched identity"),
        ([replace(FIRST, song="Unknown")], "unmatched identity"),
        ([replace(FIRST, origin="")], "insufficient evidence"),
        (
            [replace(FIRST, outcome="special", artist="", song="")],
            "insufficient evidence",
        ),
        ([FIRST, replace(SECOND, song="Another")], "conflicting evidence"),
        (
            [FIRST, replace(OFFICIAL, outcome="cancelled", artist="", song="")],
            "conflicting evidence",
        ),
    ],
)
def test_soompi_alone_defers_to_review(archive, claims, reason):
    assert replay(*claims)["reason"] == reason
    assert not public() and Song.objects.count() == 1


def test_later_contradiction_reopens_a_soompi_win(archive):
    replay(FIRST)
    replay(replace(OFFICIAL, song="Another"))
    [row] = public()
    assert row["song"]["title"] == FIRST.song
    assert row["review_status"] == "under_review"


def test_unknown_identity_is_reviewed(archive):
    assert replay(replace(OFFICIAL, artist="Unknown"))["reason"] == "unmatched identity"
    assert Artist.objects.count() == 1 and not public()


def test_broadcast_lead_cannot_turn_a_chart_award_into_an_online_award(archive):
    lead = Claim(
        kind="reddit",
        publisher="Reddit",
        outcome="not_aired",
        url="https://www.reddit.com/r/kpop/comments/example/",
    )
    replay(OFFICIAL, lead)
    assert not public()[0]["online_only"]
    replay(replace(OFFICIAL, online_only=True))
    assert public()[0]["online_only"]
    replay(OFFICIAL)
    assert not public()[0]["online_only"]


def test_postponement_without_date_stays_actionable(archive):
    replay(replace(OFFICIAL, outcome="postponed", artist="", song=""))
    assert public("episodes") == [
        {"show": archive.slug, "date": str(SAT), "status": "postponed"}
    ]
    assert ResultEvidence.objects.get().url == OFFICIAL.url
    assert WinGap.objects.get().state == "open"
    assert not public()


def test_wiki_alone_then_matching_then_disputed(archive):
    SourceApproval.objects.create(show=archive, year=2026, approved=True)

    def wiki(revision, artist):
        html = (
            "<table><tr><th>Date</th><th>Artist</th><th>Song</th></tr>"
            f"<tr><td>December 12</td><td>{artist}</td><td>{FIRST.song}</td>"
            "</tr></table>"
        )
        with patch("main.wikipedia.WikipediaClient") as client:
            client.return_value.latest_revision.return_value = RevisionPage(
                "Music Core", revision
            )
            client.return_value.html_for_revision.return_value = html
            call_command("sync_wikipedia", "--year", "2026")

    wiki("123", "ILLIT")
    assert not public() and WinGap.objects.get().state == "open"
    replay(OFFICIAL)
    win = Win.objects.get()
    wiki("124", "Illit")
    win.refresh_from_db()
    assert win.source_revision == "124" and win.source_type == "verified"
    evidence = win.result.evidence.filter(current=True)
    assert set(evidence.values_list("publisher", flat=True)) == {"Wikipedia", "MBC"}
    assert "sources" not in public()[0]
    wiki("125", "Different")
    [row] = public()
    assert row["id"] == win.pk and row["review_status"] == "under_review"
    assert Artist.objects.count() == 1


def test_scheduled_grace_midnight_and_missed_job(settings):
    for slug in WINDOWS:
        MusicShow.objects.create(slug=slug, name=slug)
    settings.RESULT_CUTOVER = "2026-12-14"

    def run(instant):
        with (
            patch("django.utils.timezone.now", return_value=instant),
            patch(
                "main.management.commands.collect_results.collect",
                return_value=([], {"source": "network failure"}),
            ) as fetch,
        ):
            call_command("collect_results")
            return fetch.call_count

    assert run(datetime(2026, 12, 13, 15, tzinfo=UTC)) == 0
    assert run(datetime(2026, 12, 14, 18, tzinfo=KST)) == 1
    assert run(datetime(2026, 12, 14, 18, 5, tzinfo=KST)) == 0
    assert run(datetime(2026, 12, 14, 21, 9, tzinfo=KST)) == 1
    assert WinGap.objects.get().state == "pending"
    assert run(datetime(2026, 12, 14, 21, 10, tzinfo=KST)) == 1
    assert WinGap.objects.get().delivery_pending
    assert run(datetime(2026, 12, 17, 0, tzinfo=KST)) == 3
    assert WinGap.objects.filter(state="open").count() == 3
    assert not EpisodeStatus.objects.exists()
    with pytest.raises(CommandError):
        call_command("collect_results", "--show", "show-k-pop", "--date", "2026-10-12")


def test_launch_history_real_apply_replay_and_ordinals():
    from .test_show_k_pop import HTML, MANIFEST

    show = MusicShow.objects.create(slug="show-k-pop", name="SHOW K-POP")
    call_command("approve_wikipedia_source", show=show.slug, year=2026)
    with patch("main.wikipedia.WikipediaClient") as client:
        client.return_value.latest_revision.return_value = RevisionPage(
            MANIFEST["title"], MANIFEST["revision_id"]
        )
        client.return_value.html_for_revision.return_value = HTML
        for _ in range(2):
            call_command("sync_wikipedia", "--show", show.slug, "--year", "2026")
    assert Win.objects.count() == ResultEvidence.objects.count() == 8
    assert Artist.objects.count() == Song.objects.count() == 4
    rows = CatalogueClient().get("/api/v1/wins", {"show": show.slug}).json()["results"]
    assert ResultEvidence.objects.filter(url=MANIFEST["url"]).count() == 8
    assert all("sources" not in r for r in rows)
    assert [
        (r["date"], r["song"]["artist"]["name"])
        for r in rows
        if r["milestones"]["song_show_win"] == 3
    ] == [("2026-12-07", "A2O Lite"), ("2026-11-23", "Illit")]
