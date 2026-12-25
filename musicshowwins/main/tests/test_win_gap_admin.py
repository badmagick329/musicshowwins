from datetime import date

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse
from restapi.tests.client import CatalogueClient

from main.models import ArchiveRefresh, Artist, EpisodeStatus, MusicShow, Song
from main.results.reconcile import reconcile

pytestmark = pytest.mark.django_db
DATE = date(2025, 12, 13)
CHART = "https://program.imbc.com/chart/12"


@pytest.fixture
def gap():
    show = MusicShow.objects.create(slug="music-core", name="Music Core")
    return reconcile(show, DATE, checks={"MBC": "unavailable"})


def detail(gap):
    return reverse("admin:main_wingap_change", args=[gap.pk])


def review(client, gap, action, **values):
    result = client.post(
        detail(gap),
        {
            "version": gap.version,
            "action": action,
            "reason": "Checked chart",
            **values,
        },
    )
    gap.refresh_from_db()
    return result


def public_results(count):
    client = CatalogueClient()
    history = client.get(
        "/api/v1/wins",
        {
            "show": "music-core",
            "date_from": DATE,
            "date_to": DATE,
        },
    ).data
    assert history["count"] == count
    shows = client.get("/api/v1/shows").data["results"]
    show = next(s for s in shows if s["slug"] == "music-core")
    assert show["total_wins"] == count
    if count:
        assert str(show["latest_win_date"]) == DATE.isoformat()
        assert history["results"][0]["song"]["title"] == "First"


def test_missing_then_alias_with_matching_reports(admin_client, admin_user, gap):
    assert gap.state == "open"
    artist = Artist.objects.create(name="Alpha")
    Song.objects.create(artist=artist, title="First")
    page = admin_client.get(detail(gap)).content.decode()
    assert "16:50 KST" in page and "unavailable" in page
    public_results(0)
    first = dict(
        url="https://www.soompi.com/article/12",
        origin="Soompi",
        artist="A",
        song="First",
        outcome="winner",
    )
    assert review(admin_client, gap, "attach", **first).status_code == 302
    assert gap.state == "open"
    public_results(0)
    response = review(
        admin_client,
        gap,
        "attach",
        artist="Alpha",
        song="First",
        outcome="winner",
        url="https://sports.khan.co.kr/article/1",
        origin="Sports Kyunghyang",
        alias="A",
        canonical=artist.pk,
    )
    assert response.status_code == 302
    assert gap.state == "resolved"
    decision = gap.decisions.latest("pk")
    assert decision.prior["state"] == "open" and decision.reason == "Checked chart"
    assert decision.actor == admin_user.username and decision.at
    public_results(1)
    reconcile(gap.show, gap.date)
    public_results(1)


def test_conflict_withdrawal_and_confirmation(admin_client, gap):
    for number, title in enumerate(("First", "Wrong")):
        response = review(
            admin_client,
            gap,
            "attach",
            url=f"{CHART}/{number}",
            artist="A",
            song=title,
            outcome="winner",
        )
        assert response.status_code == 302
    assert gap.reason == "conflicting evidence"
    page = admin_client.get(detail(gap)).content.decode()
    assert "First" in page and "Wrong" in page and f'href="{CHART}/1"' in page
    assert review(admin_client, gap, "confirm").status_code == 200
    public_results(0)
    wrong = gap.evidence.get(song="Wrong")
    assert review(admin_client, gap, "attach", withdraw=wrong.pk).status_code == 302
    assert review(admin_client, gap, "confirm").status_code == 302
    public_results(1)
    assert (
        review(
            admin_client,
            gap,
            "correction",
            url=f"{CHART}/3",
            artist="B",
            song="Replacement",
            outcome="winner",
        ).status_code
        == 302
    )
    assert gap.state == "open" and gap.reason == "correction"
    assert review(admin_client, gap, "confirm").status_code == 200
    public_results(1)


SOOMPI = dict(
    url="https://www.soompi.com/article/12",
    origin="Soompi",
    artist="A",
    song="First",
    outcome="winner",
)


SPORTS = {
    **SOOMPI,
    "url": "https://sports.khan.co.kr/article/1",
    "origin": "Sports Kyunghyang",
}


def test_attached_soompi_report_needs_no_second_source(admin_client, gap):
    assert review(admin_client, gap, "attach", **SOOMPI).status_code == 302
    assert gap.reason == "unmatched identity"
    public_results(0)
    assert review(admin_client, gap, "confirm").status_code == 302
    assert gap.state == "resolved"
    assert not gap.evidence.filter(kind="reviewer").exists()
    public_results(1)


def test_reviewer_confirmation_is_the_second_source(admin_client, admin_user, gap):
    assert review(admin_client, gap, "attach", **SPORTS).status_code == 302
    assert gap.state == "open"
    public_results(0)
    assert review(admin_client, gap, "confirm").status_code == 302
    assert gap.state == "resolved" and gap.reason == "winner"
    attestation = gap.evidence.get(kind="reviewer")
    assert attestation.publisher == admin_user.username
    assert [s["publisher"] for s in gap.public_sources] == ["Sports Kyunghyang"]
    public_results(1)
    # A later sweep that sees new evidence must not reopen the attested win.
    reconcile(gap.show, gap.date, checks={"MBC": "ok"})
    gap.refresh_from_db()
    assert gap.state == "resolved"
    public_results(1)
    assert f"#{attestation.pk}" not in str(
        admin_client.get(detail(gap)).context["form"]["withdraw"]
    )


def test_reviewer_confirmation_outranks_a_special_episode(admin_client, gap):
    special = dict(url=CHART, outcome="special")
    assert review(admin_client, gap, "no_award", **special).status_code == 302
    assert EpisodeStatus.objects.get(show=gap.show, date=DATE).status == "special"
    assert review(admin_client, gap, "reopen").status_code == 302
    assert review(admin_client, gap, "attach", **SOOMPI).status_code == 302
    # The programme's own claim still stands, so it has to be withdrawn first.
    assert review(admin_client, gap, "confirm").status_code == 200
    public_results(0)
    claim = gap.evidence.get(outcome="special", current=True)
    assert review(admin_client, gap, "attach", withdraw=claim.pk).status_code == 302
    assert review(admin_client, gap, "confirm").status_code == 302
    assert gap.state == "resolved" and gap.reason == "winner"
    assert not EpisodeStatus.objects.exists()
    public_results(1)


def test_reviewer_cannot_confirm_a_reddit_lead(admin_client, gap):
    lead = dict(
        url="https://old.reddit.com/r/kpop/comments/123",
        artist="A",
        song="First",
        outcome="winner",
    )
    assert review(admin_client, gap, "attach", **lead).status_code == 302
    assert review(admin_client, gap, "confirm").status_code == 200
    assert not gap.evidence.filter(kind="reviewer").exists()
    public_results(0)


@pytest.mark.parametrize("outcome", ["no_winner", "postponed"])
def test_sourced_no_award_reopen_stale_and_replay(admin_client, gap, outcome):
    original = gap.version
    extra = {"rescheduled_to": "2025-12-14"} if outcome == "postponed" else {}
    assert (
        review(
            admin_client,
            gap,
            "no_award",
            outcome=outcome,
            url=CHART,
            **extra,
        ).status_code
        == 302
    )
    assert gap.state == "resolved"
    assert EpisodeStatus.objects.get(show=gap.show, date=DATE).status == outcome
    if extra:
        assert str(gap.rescheduled_to) == extra["rescheduled_to"]
    public_results(0)
    stale = review(admin_client, gap, "reopen", version=original)
    assert "Reload this date" in stale.content.decode()
    assert gap.state == "resolved"
    assert review(admin_client, gap, "reopen").status_code == 302
    assert reconcile(gap.show, gap.date).state == "open"
    public_results(0)


def test_reddit_is_only_a_lead(admin_client, gap):
    for url in ("https://reddit.com/r/other/comments/1", "https://example.org/"):
        assert (
            review(
                admin_client,
                gap,
                "attach",
                url=url,
                outcome="cancelled",
            ).status_code
            == 200
        )
    assert not gap.evidence.exists()
    assert (
        review(
            admin_client,
            gap,
            "attach",
            outcome="cancelled",
            url="https://old.reddit.com/r/kpop/comments/123",
        ).status_code
        == 302
    )
    assert gap.evidence.get().kind == "reddit"
    assert review(admin_client, gap, "no_award").status_code == 200
    assert gap.state == "open" and not EpisodeStatus.objects.exists()
    public_results(0)


def test_only_reviewers_may_submit(client, django_user_model, gap):
    assert client.post(detail(gap)).status_code == 302
    staff = django_user_model.objects.create_user("viewer", is_staff=True)
    staff.user_permissions.add(Permission.objects.get(codename="view_wingap"))
    client.force_login(staff)
    assert "Save review" not in client.get(detail(gap)).content.decode()
    assert review(client, gap, "insufficient").status_code == 403
    staff.user_permissions.add(Permission.objects.get(codename="change_wingap"))
    assert review(client, gap, "insufficient", reason=" ").status_code == 200
    assert review(client, gap, "insufficient").status_code == 302
    assert gap.decisions.latest("pk").actor == "viewer"
    assert gap.reason == "insufficient" and gap.state == "open"


def test_queue_filters_and_raw_creation_blocked(admin_client, gap):
    url = reverse("admin:main_wingap_changelist")
    assert (
        detail(gap)
        in admin_client.get(url, {"age": "week", "state": "open"}).content.decode()
    )
    assert (
        detail(gap) not in admin_client.get(url, {"state": "resolved"}).content.decode()
    )
    for model in ("win", "episodestatus", "wingap"):
        assert admin_client.get(reverse(f"admin:main_{model}_add")).status_code == 403


def test_refresh_outage_preserves_decision_and_retry(
    admin_client, gap, monkeypatch, django_capture_on_commit_callbacks
):
    def unavailable():
        raise RuntimeError("Unavailable")

    monkeypatch.setattr(
        "main.cache_invalidation.invalidate_public_archive_cache", unavailable
    )
    with django_capture_on_commit_callbacks(execute=True):
        response = review(
            admin_client,
            gap,
            "confirm",
            outcome="winner",
            url=CHART,
            artist="A",
            song="First",
        )
    assert response.status_code == 302
    assert gap.state == "resolved" and ArchiveRefresh.objects.exists()
    public_results(1)
