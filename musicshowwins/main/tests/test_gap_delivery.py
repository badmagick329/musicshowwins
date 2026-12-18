from datetime import date, datetime
from unittest.mock import Mock

import pytest
import requests
from django.core.management import call_command
from django.core.management.base import CommandError

from main.models import EpisodeStatus, MusicShow, WinGap
from main.results.calendar import KST

pytestmark = pytest.mark.django_db


class Tracker:
    def __init__(self):
        self.tickets = {}
        self.posts = []
        self.status = 200
        self.timeout = False
        self.stale_search = False
        self.inventory_offsets = []

    def request(self, method, url, *, headers, params, json, **options):
        assert headers["Authorization"] == "Bearer fake"
        assert not options["allow_redirects"]
        path = url.removeprefix("https://badmagick.youtrack.cloud/api/")
        response = Mock(status_code=self.status)
        if self.status != 200:
            return response
        if method == "POST":
            self.posts.append(json)
            if path == "issues":
                assert json["project"] == {"id": "0-25"}
                assert json["customFields"][0]["value"]["name"] == "Task"
                key = f"KPW-{len(self.tickets) + 1}"
                self.tickets[key] = {"idReadable": key}
            else:
                key = path.split("/")[1]
            result = self.tickets[key]
            result.update(json)
            if "customFields" in json:
                state = json["customFields"][-1]["value"]["name"]
                result["resolved"] = 42 if state == "Fixed" else None
            if self.timeout:
                self.timeout = False
                raise requests.Timeout("fake secret in exception")
        elif path == "admin/projects":
            result = [{"id": "0-25", "shortName": "KPW"}]
        elif path == "issues":
            assert "win-gap:" in params["query"]
            result = [] if self.stale_search else list(self.tickets.values())
        elif path == "admin/projects/0-25/issues":
            start = params["$skip"]
            self.inventory_offsets.append(start)
            result = list(self.tickets.values())[start : start + params["$top"]]
        else:
            result = self.tickets[path.split("/")[1]]
        response.json.return_value = result
        return response


@pytest.fixture
def tracker(settings, monkeypatch):
    tracker = Tracker()
    settings.YOUTRACK_TOKEN = "fake"
    monkeypatch.setattr(requests, "request", tracker.request)
    return tracker


def create_gap(slug="music-core"):
    show, _ = MusicShow.objects.get_or_create(slug=slug, defaults={"name": slug})
    return WinGap.objects.create(
        show=show,
        date=date(2026, 12, 12),
        state="open",
        reason="conflict",
        expected_at=datetime(2026, 12, 12, 16, 50, tzinfo=KST),
        delivery_pending=True,
        checks={"MBC": {"status": "failed", "at": "2026-12-12T20:01:00+09:00"}},
    )


def test_lost_create_and_same_day_different_show(tracker):
    first = create_gap()
    tracker.timeout = True
    with pytest.raises(CommandError):
        call_command("deliver_win_gaps")
    first.refresh_from_db()
    assert first.delivery_pending and first.retry_at and not first.issue_id
    assert "secret" not in first.delivery_error
    tracker.stale_search = True
    other = create_gap("inkigayo")
    call_command("deliver_win_gaps", "--retry-now")
    call_command("deliver_win_gaps", "--reconcile")
    first.refresh_from_db()
    other.refresh_from_db()
    assert first.issue_id == "KPW-1" and other.issue_id == "KPW-2"
    assert not first.delivery_pending and not first.delivery_error
    assert len(tracker.posts) == len(tracker.tickets) == 2
    assert tracker.inventory_offsets[0] == 0


@pytest.mark.parametrize("error", ["Missing YOUTRACK_TOKEN", "HTTP 403", "HTTP 429"])
def test_visible_retry(tracker, settings, error):
    gap = create_gap()
    if error.startswith("Missing"):
        settings.YOUTRACK_TOKEN = ""
    else:
        tracker.status = int(error[-3:])
    with pytest.raises(CommandError):
        call_command("deliver_win_gaps")
    gap.refresh_from_db()
    assert error in gap.delivery_error and gap.delivery_attempts == 1
    settings.YOUTRACK_TOKEN = "fake"
    tracker.status = 200
    call_command("deliver_win_gaps")
    assert not tracker.posts
    call_command("deliver_win_gaps", "--retry-now")
    gap.refresh_from_db()
    assert gap.issue_id == "KPW-1" and not gap.delivery_pending


def test_conflict_drift_correction_and_reopening(tracker):
    gap = create_gap()
    for artist, song in [("A", "First"), ("B", "Other")]:
        gap.evidence.create(
            artist=artist,
            song=song,
            publisher="MBC",
            kind="official",
            outcome="win",
            url=f"https://www.mbcplus.com/{song}?seq=4&token=hidden",
        )
    call_command("deliver_win_gaps")
    ticket = tracker.tickets["KPW-1"]
    assert ticket["summary"].startswith("[Win gap] 2026-12-12 · ")
    for expected in (
        "win-gap:music-core:2026-12-12",
        "A — First",
        "B — Other",
        "failed",
        "https://www.mbcplus.com/First?seq=4",
        "collect_results",
        "python .ignore/deployment/catalogue.py gap music-core 2026-12-12",
        "/admin/main/wingap/",
    ):
        assert expected in ticket["description"]
    assert "hidden" not in ticket["description"]
    assert "api.kpopwins.info/api/" not in ticket["description"]
    ticket["description"] += "\nKeep this note"
    ticket["summary"] += " (investigating)"
    ticket["resolved"] = 42
    call_command("deliver_win_gaps", "--reconcile")
    gap.refresh_from_db()
    assert gap.state == "open" and ticket["resolved"] is None
    gap.checks["MBC"]["at"] = "2026-12-13T01:00:00+09:00"
    gap.save()
    call_command("deliver_win_gaps", "--reconcile")
    assert len(tracker.posts) == 2
    gap.state = "resolved"
    gap.reason = "cancelled"
    gap.delivery_pending = True
    gap.save()
    EpisodeStatus.objects.create(show=gap.show, date=gap.date, status="cancelled")
    call_command("deliver_win_gaps")
    assert ticket["resolved"] and "Cancelled without award" in ticket["description"]
    assert ticket["description"].endswith("Keep this note")
    assert ticket["summary"].endswith("(investigating)")
    gap.refresh_from_db()
    gap.state = "open"
    gap.delivery_pending = True
    gap.save()
    call_command("deliver_win_gaps")
    assert len(tracker.tickets) == 1 and ticket["resolved"] is None


def test_duplicate_key_stops_delivery(tracker):
    gap = create_gap()
    tracker.timeout = True
    with pytest.raises(CommandError):
        call_command("deliver_win_gaps")
    tracker.tickets["KPW-2"] = dict(tracker.tickets["KPW-1"], idReadable="KPW-2")
    with pytest.raises(CommandError):
        call_command("deliver_win_gaps", "--retry-now")
    gap.refresh_from_db()
    assert "Multiple KPW issues" in gap.delivery_error
    assert len(tracker.posts) == 1


def test_interrupted_worker_recovers_from_later_inventory_page(tracker, monkeypatch):
    gap = create_gap()
    tracker.stale_search = True
    for number in range(1, 52):
        key = f"KPW-{number}"
        tracker.tickets[key] = {
            "idReadable": key,
            "description": "Example win-gap:music-core:2026-12-12",
        }

    def crash(method, *args, **kwargs):
        response = tracker.request(method, *args, **kwargs)
        if method == "POST":
            raise SystemExit
        return response

    monkeypatch.setattr(requests, "request", crash)
    with pytest.raises(SystemExit):
        call_command("deliver_win_gaps")
    gap.refresh_from_db()
    assert gap.delivery_pending and "Uncertain create" in gap.delivery_error
    monkeypatch.setattr(requests, "request", tracker.request)
    tracker.status = 403
    with pytest.raises(CommandError):
        call_command("deliver_win_gaps", "--reconcile")
    tracker.status = 200
    call_command("deliver_win_gaps", "--reconcile", "--retry-now")
    gap.refresh_from_db()
    assert gap.issue_id == "KPW-52" and not gap.delivery_error
    assert tracker.inventory_offsets == [0, 50, 52]
    assert len(tracker.posts) == 1


def test_failed_connection_before_create_replays_automatically(tracker, monkeypatch):
    gap = create_gap()

    def offline(method, *args, **kwargs):
        if method == "POST":
            raise requests.ConnectTimeout()
        return tracker.request(method, *args, **kwargs)

    monkeypatch.setattr(requests, "request", offline)
    with pytest.raises(CommandError):
        call_command("deliver_win_gaps")
    monkeypatch.setattr(requests, "request", tracker.request)
    call_command("deliver_win_gaps", "--retry-now")
    gap.refresh_from_db()
    assert gap.issue_id == "KPW-1" and len(tracker.posts) == 1


def test_absent_key_requires_explicit_scoped_recovery(tracker, monkeypatch):
    gap = create_gap()
    key = "win-gap:music-core:2026-12-12"

    def lost(method, *args, **kwargs):
        if method == "POST":
            raise requests.ReadTimeout()
        return tracker.request(method, *args, **kwargs)

    monkeypatch.setattr(requests, "request", lost)
    with pytest.raises(CommandError):
        call_command("deliver_win_gaps")
    monkeypatch.setattr(requests, "request", tracker.request)
    with pytest.raises(CommandError):
        call_command("deliver_win_gaps", "--reconcile", "--retry-now")
    gap.refresh_from_db()
    assert gap.delivery_pending and key in gap.delivery_error
    create_gap("inkigayo")
    for args in (
        ["--confirmed-absent", key],
        ["--retry-now", "--confirmed-absent", "win-gap:music-core:2026-13-12"],
        ["--retry-now", "--confirmed-absent", "win-gap:inkigayo:2026-12-12"],
    ):
        with pytest.raises(CommandError):
            call_command("deliver_win_gaps", *args)
    assert not tracker.posts
    call_command("deliver_win_gaps", "--retry-now", "--confirmed-absent", key)
    gap.refresh_from_db()
    assert gap.issue_id == "KPW-1" and not gap.delivery_pending
    assert len(tracker.posts) == 1


def test_change_during_create_stays_queued(tracker, monkeypatch):
    gap = create_gap()

    def request(method, *args, **kwargs):
        if method == "POST":
            WinGap.objects.filter(pk=gap.pk).update(version=1, reason="late report")
        return tracker.request(method, *args, **kwargs)

    monkeypatch.setattr(requests, "request", request)
    call_command("deliver_win_gaps")
    gap.refresh_from_db()
    assert gap.issue_id == "KPW-1" and gap.delivery_pending
    call_command("deliver_win_gaps")
    gap.refresh_from_db()
    assert not gap.delivery_pending
    assert tracker.tickets["KPW-1"]["summary"].endswith("late report")
