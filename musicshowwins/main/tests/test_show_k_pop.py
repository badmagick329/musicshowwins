import json
from collections import Counter
from datetime import date, timedelta
from importlib import import_module
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from django.apps import apps
from django.core.management import call_command
from django.db import connection

from main.models import Artist, ImportRun, MusicShow, SourceApproval, SourcePage, Win
from main.wikipedia import parse_wikipedia_html

HERE = Path(__file__).parent
HTML = (HERE / "fixtures/show_k_pop_2026.html").read_text(encoding="utf-8")
MANIFEST = json.loads(
    (HERE.parent / "data/show_k_pop_2026.json").read_text(encoding="utf-8")
)
NEXT_YEAR = """
<h3>2027</h3>
<table><tr><th>Date</th><th>Artist</th><th>Song</th></tr>
<tr><td>January 4</td><td>Next<sup>[a]</sup></td><td>Song A †</td></tr></table>
"""


def test_launch_history_matches_reviewed_episodes_and_third_wins():
    combined = HTML + NEXT_YEAR
    rows = parse_wikipedia_html(combined, 2026).wins
    assert len(rows) == len(MANIFEST["rows"]) == 8
    counts = Counter()
    thirds = []
    for index, (win, entry) in enumerate(zip(rows, MANIFEST["rows"], strict=True)):
        assert entry["episode"] == index + 1
        assert win.date == date(2026, 10, 19) + timedelta(weeks=index)
        assert win.date.isoformat() == entry["date"]
        assert win.artist == entry["source_artist"] == entry["artist"]
        assert win.song == entry["source_song"] == entry["song"]
        counts[win.artist, win.song] += 1
        if counts[win.artist, win.song] == 3:
            thirds.append((win.artist, win.date))
    assert counts == {
        ("Soyeon", "I'm Gonna Toesa"): 1,
        ("A2O Lite", "Neon"): 3,
        ("Illit", "You're Under Arrest"): 3,
        ("Tomorrow X Together", "Angel Bite"): 1,
    }
    assert thirds == [
        ("Illit", date(2026, 11, 23)),
        ("A2O Lite", date(2026, 12, 7)),
    ]
    next_rows = parse_wikipedia_html(combined, 2027).wins
    assert [row.as_dict() for row in next_rows] == [
        {"date": "2027-01-04", "artist": "Next", "song": "Song A"}
    ]


@pytest.mark.django_db
def test_prelaunch_claim_is_rejected_before_it_can_create_a_gap():
    from django.core.management.base import CommandError

    from main.models import WinGap
    from main.wikipedia import RevisionPage

    show = MusicShow.objects.create(slug="show-k-pop", name="SHOW K-POP")
    SourceApproval.objects.create(show=show, year=2026, approved=True)
    with patch("main.wikipedia.WikipediaClient") as client:
        client.return_value.latest_revision.return_value = RevisionPage(
            "Show K-Pop", "1"
        )
        client.return_value.html_for_revision.return_value = HTML.replace(
            "October 19", "October 12"
        )
        with pytest.raises(CommandError, match="before its launch"):
            sync("--year", "2026")
    assert not WinGap.objects.exists() and not Win.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_upgrade_preserves_original_show_ids_and_can_run_again():
    migration = import_module("main.migrations.0019_show_k_pop")
    original = json.loads((HERE.parent / "data/bootstrap.json").read_bytes())["shows"]
    ids = {row["slug"]: MusicShow.objects.create(**row).pk for row in original}
    with connection.schema_editor(atomic=False) as editor:
        migration.register_show(apps, editor)
        migration.register_show(apps, editor)
    assert MusicShow.objects.count() == 7
    assert MusicShow.objects.get(slug="show-k-pop", active=True).name == "SHOW K-POP"
    assert dict(MusicShow.objects.filter(slug__in=ids).values_list("slug", "pk")) == ids
    assert not SourceApproval.objects.exists()


def sync(*args):
    stdout = StringIO()
    call_command(
        "sync_wikipedia", "--format=json", "--skip-cache-refresh", *args, stdout=stdout
    )
    return json.loads(stdout.getvalue())


@pytest.mark.django_db
def test_redirect_dry_run_default_years_and_annual_rejection():
    show = MusicShow.objects.create(slug="show-k-pop", name="SHOW K-POP")
    requested = []

    def respond(url, *, params, **kwargs):
        response = Mock(status_code=200)
        if params["action"] == "query":
            requested.append(params["titles"])
            assert params["redirects"] == "1"
            page = {"title": "Show K-Pop", "revisions": [{"revid": 1390208712}]}
            response.json.return_value = {"query": {"pages": [page]}}
        else:
            assert params["oldid"] == "1390208712"
            response.json.return_value = {
                "parse": {"text": HTML + NEXT_YEAR, "revid": 1390208712}
            }
        return response

    with patch("requests.Session.get", side_effect=respond):
        args = ("--show", "show-k-pop", "--year", "2026")
        dry = sync(*args, "--dry-run")
        assert dry["wins_added"] == 8
        assert dry["pages"][0]["page_title"] == MANIFEST["title"]
        assert dry["pages"][0]["revision"] == MANIFEST["revision_id"]
        assert not ImportRun.objects.exists()
        with patch("django.utils.timezone.localdate") as clock:
            clock.return_value = date(2026, 12, 13)
            assert sync("--dry-run") == dry
        assert requested == ["List of Show K-Pop Chart winners (2026)"] * 2
        assert sync(*args)["unapproved_pages"] == 1
        SourceApproval.objects.create(show=show, year=2026, approved=True)
        assert sync("--year", "2027")["unapproved_pages"] == 1
        assert requested[-1] == "List of Show K-Pop Chart winners (2027)"
    assert not SourcePage.objects.exists()
    assert not Win.objects.exists()
    assert not Artist.objects.exists()
