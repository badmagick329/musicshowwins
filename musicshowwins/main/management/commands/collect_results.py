"""Poll the Korean episode calendar, or replay one date without moving the clock."""

import json
from datetime import date, timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from main.cache_invalidation import CacheInvalidationError, flush_refresh
from main.management.commands.sync_wikipedia import wikipedia_sync_lock
from main.models import ArchiveRefresh, MusicShow, WinGap
from main.results.calendar import KST, WINDOWS, overdue, scheduled, window
from main.results.providers import collect
from main.results.reconcile import reconcile


def due(now):
    if not settings.RESULT_CUTOVER:
        raise CommandError("Set RESULT_CUTOVER to the first reporting date in KST.")
    first = date.fromisoformat(settings.RESULT_CUTOVER)
    today = now.astimezone(KST).date()
    existing = {
        (g.show.slug, g.date): g
        for g in WinGap.objects.select_related("show").filter(date__gte=first)
    }
    moved = {
        (g.show.slug, g.rescheduled_to) for g in existing.values() if g.rescheduled_to
    }
    # A bounded catch-up drains across polls, including dates missed during outages.
    candidates = []
    for show in MusicShow.objects.filter(active=True):
        if show.slug not in WINDOWS:
            continue
        for offset in range((today - first).days + 1):
            day = today - timedelta(days=offset)
            key = show.slug, day
            if key not in moved and not scheduled(*key):
                continue
            start, end = window(*key)
            if now < start:
                continue
            prior = existing.get(key)
            if prior and prior.last_checked:
                elapsed = now - prior.last_checked
                if now <= overdue(end):
                    pause = timedelta(minutes=15)
                elif prior.state == "resolved" and (today - day).days > 2:
                    continue
                else:
                    pause = timedelta(hours=4 if (today - day).days <= 2 else 24)
                if elapsed < pause and not (
                    prior.state == "pending" and now >= overdue(end)
                ):
                    continue
            candidates.append((prior.last_checked if prior else None, show, day))
    candidates.sort(key=lambda x: (x[2] != today, x[0] is not None, x[0]))
    return [(s, d) for _, s, d in candidates[:12]]


class Command(BaseCommand):
    help = "Collect dated results. With no date, poll due episodes since cutover."

    def add_arguments(self, parser):
        parser.add_argument("--show", choices=tuple(WINDOWS))
        parser.add_argument("--date", type=date.fromisoformat)
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--skip-cache-refresh", action="store_true")
        parser.add_argument(
            "--notify-historical",
            action="store_true",
            help="Enqueue a reviewed actionable historical gap.",
        )

    def handle(self, *args, **options):
        now = timezone.now()
        slug, day = options["show"], options["date"]
        dry = options["dry_run"]
        if bool(slug) != bool(day) or (options["notify_historical"] and not day):
            raise CommandError("Supply --show and --date together.")
        with wikipedia_sync_lock():
            if day:
                show = MusicShow.objects.filter(slug=slug, active=True).first()
                if (
                    not show
                    or day > now.astimezone(KST).date()
                    or not (
                        scheduled(slug, day)
                        or WinGap.objects.filter(show=show, rescheduled_to=day).exists()
                    )
                ):
                    raise CommandError("Not a scheduled Korean episode date.")
                targets = [(show, day)]
            else:
                targets = due(now)
            for show, day in targets:
                claims, checks = collect(show.slug, day)
                try:
                    result = reconcile(
                        show,
                        day,
                        claims,
                        checks=checks,
                        dry_run=dry,
                        now=now,
                        notify=options["notify_historical"],
                    )
                except ValidationError as exc:
                    raise CommandError("; ".join(exc.messages)) from exc
                self.stdout.write(
                    json.dumps(
                        dict(
                            show=show.slug,
                            date=str(day),
                            state=result.state,
                            reason=result.reason,
                            checks=checks,
                            dry_run=dry,
                            last_success=str(result.last_success or ""),
                            lag_minutes=max(
                                0, int((now - result.expected_at).total_seconds() / 60)
                            ),
                            claims=[
                                dict(
                                    publisher=c.publisher,
                                    artist=c.artist,
                                    song=c.song,
                                    outcome=c.outcome,
                                    url=c.url,
                                    online_only=c.online_only,
                                )
                                for c in claims
                            ],
                        ),
                        ensure_ascii=False,
                    )
                )
            if not dry and not options["skip_cache_refresh"]:
                try:
                    flush_refresh()
                except CacheInvalidationError as exc:
                    raise CommandError(str(exc)) from exc
            self.stdout.write(
                json.dumps(
                    dict(
                        checked=len(targets),
                        unresolved=WinGap.objects.filter(state="open").count(),
                        notifications=WinGap.objects.filter(
                            delivery_pending=True
                        ).count(),
                        refresh_pending=ArchiveRefresh.objects.exists(),
                    )
                )
            )
