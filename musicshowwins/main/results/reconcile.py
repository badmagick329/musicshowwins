"""One locked decision per episode. All providers are evaluated together."""

import hashlib
import json
from dataclasses import asdict
from datetime import date
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from main.cache_invalidation import request_refresh
from main.models import (
    Artist,
    ArtistAlias,
    EpisodeStatus,
    MusicShow,
    ResultDecision,
    ResultEvidence,
    Song,
    Win,
    WinGap,
    normalize_key,
    normalize_text,
)

from .calendar import actionable, overdue, scheduled, window

# Explicit revision approval can only authorize history through this baseline.
HISTORY_END = date(2026, 12, 11)


@cache
def launch_rows():
    path = Path(__file__).parents[1] / "data" / "show_k_pop_2026.json"
    return {
        date.fromisoformat(r["date"]): r for r in json.loads(path.read_text())["rows"]
    }


def reviewed_row(show, candidate):
    if show.slug != "show-k-pop":
        return candidate.date <= HISTORY_END
    row = launch_rows().get(candidate.date)
    return bool(
        row
        and (candidate.artist, candidate.song)
        == (row["source_artist"], row["source_song"])
    )


def validate_claim(slug, claim, *, wiki=False):
    allowed = {
        "reddit": {"reddit.com", "www.reddit.com", "old.reddit.com"},
    }
    if claim.kind in ("report", "official"):
        from .providers import OFFICIAL_HOSTS, REPORT_HOSTS

        allowed["report"] = REPORT_HOSTS.get(claim.publisher, set())
        allowed["official"] = OFFICIAL_HOSTS.get(slug, set())
    if wiki:
        allowed["wikipedia"] = {"en.wikipedia.org"}
    URLValidator(schemes=["https"])(claim.url)
    url = urlsplit(claim.url)
    if (
        url.hostname not in allowed.get(claim.kind, set())
        or url.username
        or url.password
        or ":" in url.netloc
        or len(claim.url) > 1000
    ):
        raise ValidationError("Use an approved public result URL for this show.")
    for key, maximum in (
        ("artist", 200),
        ("song", 300),
        ("publisher", 100),
        ("origin", 150),
        ("revision", 80),
    ):
        value = getattr(claim, key)
        if (
            not isinstance(value, str)
            or len(value) > maximum
            or not value.isprintable()
        ):
            raise ValidationError(f"Invalid {key}.")
    if not claim.publisher.strip() or claim.outcome not in {
        "winner",
        "withdrawn",
        *EpisodeStatus.Status.values,
    }:
        raise ValidationError("Unknown outcome or missing publisher.")
    if not isinstance(claim.online_only, bool):
        raise ValidationError("Invalid online award flag.")
    if claim.published_at and timezone.is_naive(claim.published_at):
        raise ValidationError("Give the publication time with a timezone.")


def artist_matches(artist):
    key = normalize_key(artist)
    return Artist.objects.filter(
        Q(identity_key=key) | Q(aliases__normalized_name=key)
    ).distinct()


def match(artist, title):
    artists = artist_matches(artist)
    if artists.count() != 1:
        return None
    return Song.objects.filter(
        artist=artists.first(), normalized_title=normalize_key(title)
    ).first()


def identity(e):
    if e.outcome != "winner":
        return e.outcome
    if e.matched_song_id:
        return ("song", e.matched_song_id)
    return ("unmatched", normalize_key(e.artist), normalize_key(e.song))


def eligible(evidence):
    if any(e.kind == "official" for e in evidence):
        return True
    reports = [e for e in evidence if e.kind == "report" and normalize_key(e.origin)]
    if reports and any(e.kind == "reviewer" for e in evidence):
        return True
    return any(
        normalize_key(a.origin) != normalize_key(b.origin)
        and a.publisher != b.publisher
        and urlsplit(a.url).hostname != urlsplit(b.url).hostname
        for a in reports
        for b in reports
    )


def attest(gap, rows, actor, dry_run):
    """Record the confirming reviewer as the second source for a lone report.

    The owner ruled on 2026-12-16 that a reviewer who confirms a winner counts
    as the second independent source. The attestation is stored as evidence so
    the win stays eligible when the date is decided again, and so the history
    shows who vouched for it. A Reddit lead or a Wikipedia row alone still
    cannot carry a win, and competing winner claims must be withdrawn first.
    """
    winners = [r for r in rows if r.outcome == "winner" and r.kind == "report"]
    if (
        not any(normalize_key(e.origin) for e in winners)
        or eligible([r for r in rows if r.outcome == "winner"])
        or len({identity(e) for e in winners}) != 1
    ):
        return
    report = winners[0]
    row = ResultEvidence(
        gap=gap,
        publisher=actor[:100],
        kind="reviewer",
        origin="reviewer",
        # No public page backs an attestation; the decision history names it.
        url="",
        artist=report.artist,
        song=report.song,
        outcome="winner",
        online_only=report.online_only,
        matched_song=report.matched_song,
    )
    if not dry_run:
        row.save()
    rows.append(row)


def snapshot(gap):
    return dict(
        state=gap.state,
        reason=gap.reason,
        win=gap.win_id,
        sources=gap.public_sources,
        rescheduled_to=str(gap.rescheduled_to or ""),
    )


def merge(gap, claims, dry_run):
    rows = list(gap.evidence.filter(current=True)) if gap.pk else []
    changed = False
    for claim in claims:
        values = asdict(claim)
        previous = next(
            (
                e
                for e in rows
                if e.url == claim.url or (e.kind == claim.kind == "wikipedia")
            ),
            None,
        )
        if previous:
            if previous.outcome == "withdrawn" and claim.url == previous.url:
                # Re-polling a rejected source cannot undo a review.
                continue
            if all(getattr(previous, k) == v for k, v in values.items()):
                continue
            if not dry_run:
                previous.current = False
                previous.save(update_fields=["current"])
            rows.remove(previous)
        changed = True
        row = ResultEvidence(gap=gap, **values)
        if not dry_run:
            row.save()
        rows.append(row)
    for row in rows:
        if row.outcome == "winner":
            song = match(row.artist, row.song)
            if row.matched_song != song:
                row.matched_song = song
                if not dry_run:
                    row.save(update_fields=["matched_song"])
    return rows, changed


def decide(gap, rows, win, status, now, *, history, action):
    current = [e for e in rows if e.outcome != "withdrawn"]
    facts = [e for e in current if e.kind != "reddit"]
    choices = {identity(e) for e in facts if e.outcome != "not_aired"}
    if win:
        choices.add(("song", win.song_id))
    if (
        status
        and status.status not in ("not_aired", "postponed")
        and not (history and status.source_page_id)
        # A confirmation outranks the stored status. Current claims that still
        # carry that status remain in `facts` and block it as a conflict.
        and action != "confirm"
    ):
        choices.add(status.status)
    if action in ("insufficient", "correction", "reopen"):
        return "open", action, []
    if len(choices) > 1:
        return "open", "conflicting evidence", []
    if any(e.outcome == "withdrawn" for e in rows) and not eligible(facts):
        return "open", "withdrawn evidence", []
    winners = [e for e in facts if e.outcome == "winner"]
    if winners:
        if artist_matches(winners[0].artist).count() > 1:
            return "open", "ambiguous artist", []
        if not winners[0].matched_song_id and not history:
            return "open", "unmatched identity", []
        if win or history or eligible(winners):
            return "resolved", "winner", winners
    elif win:
        return "resolved", "winner", []
    elif facts:
        outcome = next(
            (e.outcome for e in facts if e.outcome != "not_aired"), "not_aired"
        )
        if history and all(e.kind == "wikipedia" for e in facts):
            return "resolved", outcome, facts
        support = [e for e in facts if e.outcome == outcome and e.kind != "wikipedia"]
        if support and (
            action == "no_award" or (outcome != "not_aired" and eligible(support))
        ):
            return "resolved", outcome, support
    if status and not winners and status.status != "not_aired":
        return "resolved", status.status, []
    if now >= overdue(gap.expected_at):
        return "open", "insufficient evidence" if current else "missing result", []
    return "pending", "awaiting evidence", []


def confirm_identity(rows, dry_run):
    winners = [r for r in rows if r.outcome == "winner" and r.kind != "reddit"]
    if (
        not eligible(winners)
        or len({identity(e) for e in winners}) != 1
        or any(e.outcome not in ("winner", "withdrawn", "not_aired") for e in rows)
    ):
        raise ValidationError("Resolve competing claims and meet the evidence rule.")
    row = winners[0]
    if row.matched_song_id:
        return
    name, title = normalize_text(row.artist), normalize_text(row.song)
    if not name or not title:
        raise ValidationError("A complete artist and song are required.")
    matches = artist_matches(name)
    if matches.count() > 1:
        raise ValidationError("Ambiguous artist. Resolve the catalogue identity first.")
    if not dry_run:
        artist = matches.first() or Artist.objects.create(name=name)
        song = Song.objects.create(artist=artist, title=title)
        for e in winners:
            e.matched_song = song
            e.save(update_fields=["matched_song"])


@transaction.atomic
def reconcile(
    show,
    day,
    claims=(),
    *,
    checks=None,
    now=None,
    dry_run=False,
    history=False,
    source=None,
    action="",
    actor="collector",
    reason="",
    version=None,
    alias=None,
    rescheduled_to=None,
    notify=False,
):
    now = now or timezone.now()
    if not dry_run:
        # Lock the parent even before the first gap or win exists.
        MusicShow.objects.select_for_update().get(pk=show.pk)
    gaps = WinGap.objects if dry_run else WinGap.objects.select_for_update()
    gap = gaps.filter(show=show, date=day).first()
    if gap is None:
        gap = WinGap(show=show, date=day, expected_at=window(show.slug, day)[1])
    if action and (version != gap.version or not reason.strip()):
        raise ValidationError("Review changed or missing reason. Reload this date.")
    for c in claims:
        withdrawal = (
            c.outcome == "withdrawn"
            and action
            and gap.pk
            and (
                gap.evidence.filter(
                    url=c.url, kind=c.kind, publisher=c.publisher, current=True
                ).exists()
            )
        )
        validate_claim(show.slug, c, wiki=source is not None or withdrawal)
    before = snapshot(gap)
    if show.slug == "show-k-pop" and day in launch_rows():
        gap.episode = str(launch_rows()[day]["episode"])
    elif show.slug == "show-k-pop" and day == date(2026, 12, 14):
        gap.episode = "9"
    if not dry_run and not gap.pk:
        gap.save()
    if alias and not dry_run:
        name, artist = alias
        if Artist.objects.filter(identity_key=normalize_key(name)).exists() or (
            ArtistAlias.objects.filter(normalized_name=normalize_key(name)).exists()
        ):
            raise ValidationError("This credit is already in the catalogue.")
        ArtistAlias.objects.create(alias=name, artist=artist)
    rows, changed = merge(gap, claims, dry_run)
    win = Win.objects.filter(show=show, date=day).first()
    status = EpisodeStatus.objects.filter(show=show, date=day).first()
    check_change = False
    if checks is not None:
        check_change = any(
            gap.checks.get(k, {}).get("status") != v for k, v in checks.items()
        )
        gap.last_checked = now
        gap.checks = {
            **gap.checks,
            **{k: {"at": now.isoformat(), "status": v} for k, v in checks.items()},
        }
        if "ok" in checks.values():
            gap.last_success = now
    if action == "confirm" and not win:
        attest(gap, rows, actor, dry_run)
        confirm_identity(rows, dry_run)
    digest = hashlib.sha256(
        repr(
            sorted(
                (e.url, str(identity(e)), e.origin, e.kind, e.online_only) for e in rows
            )
        ).encode()
    ).hexdigest()
    if gap.reviewed == digest and not action:
        if not dry_run and checks is not None:
            if (gap.issue_id and check_change) or (notify and gap.state == "open"):
                gap.delivery_pending = True
                gap.version += 1
            gap.save()
        return gap
    state, why, accepted = decide(
        gap, rows, win, status, now, history=history, action=action
    )
    if (
        not scheduled(show.slug, day)
        and not history
        and not WinGap.objects.filter(show=show, rescheduled_to=day).exists()
    ):
        state, why, accepted = "open", "unexpected award date", []
    if action == "confirm" and (why != "winner" or not eligible(accepted)):
        raise ValidationError("A verified winner is required.")
    if action == "no_award" and (win or not accepted or why == "winner"):
        raise ValidationError("A sourced episode status without a winner is required.")
    if rescheduled_to:
        if why != "postponed" or rescheduled_to <= day:
            raise ValidationError("Choose a later date for a sourced postponement.")
        gap.rescheduled_to = rescheduled_to
    if why == "postponed" and not gap.rescheduled_to:
        state, why = "open", "postponed without new date"
    gap.state, gap.reason = state, why
    if accepted:
        gap.public_sources = [
            {"publisher": e.publisher, "url": e.url}
            for e in accepted
            if e.kind != "reviewer"
        ]
    elif state == "open":
        gap.public_sources = []
    if dry_run:
        return gap
    public_change = False
    if accepted and why == "winner":
        # A reviewed historical win can be enriched by an explicit dated report
        # even when the original chart has no machine-readable broadcast flag.
        online = any(
            e.online_only
            and (
                e.kind == "official" or (e.kind == "report" and e.origin == "kbs-chart")
            )
            for e in accepted
        ) or eligible([e for e in accepted if e.online_only])
        if not win:
            e = accepted[0]
            if not e.matched_song_id:
                artist = artist_matches(e.artist).first() or Artist.objects.create(
                    name=e.artist
                )
                e.matched_song = Song.objects.create(artist=artist, title=e.song)
                e.save(update_fields=["matched_song"])
            win = Win.objects.create(
                show=show,
                date=day,
                song=e.matched_song,
                online_only=online,
                source_type=Win.SourceType.WIKIPEDIA
                if history
                else Win.SourceType.VERIFIED,
                source_page=source,
                source_revision=source.latest_revision if source else None,
            )
            if status:
                status.delete()
            public_change = True
        elif online != win.online_only:
            win.online_only = online
            win.save(update_fields=["online_only"])
            public_change = True
    elif accepted:
        outcome = accepted[0].outcome
        public_change = not status or status.status != outcome
        if public_change:
            provenance = {}
            if history and source:
                provenance = {
                    "source_page": source,
                    "source_revision": source.latest_revision,
                }
            EpisodeStatus.objects.update_or_create(
                show=show,
                date=day,
                defaults={"status": outcome, "label": reason[:200], **provenance},
            )
    gap.win = win
    gap.reviewed = (
        digest
        if action in ("no_award", "confirm", "correction", "reopen", "insufficient")
        and why != "postponed without new date"
        else ""
    )
    after = snapshot(gap)
    if (
        before != after
        or action
        or changed
        or (notify and state == "open")
        or (gap.issue_id and check_change)
    ):
        gap.version += 1
        if gap.issue_id or (state == "open" and (notify or actionable(day))):
            gap.delivery_pending = True
            gap.retry_at = None
        ResultDecision.objects.create(
            gap=gap,
            actor=actor,
            prior=before,
            decision={**after, "evidence": [e.pk for e in rows], "action": action},
            reason=reason or why,
        )
    gap.save()
    if (
        public_change
        or before["sources"] != gap.public_sources
        or (before["state"] != state and "open" in (before["state"], state))
    ):
        request_refresh()
    return gap
