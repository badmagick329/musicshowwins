from __future__ import annotations

import json
from contextlib import contextmanager

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone

from main.cache_invalidation import (
    CacheInvalidationError,
    flush_refresh,
    invalidate_public_archive_cache,
    request_refresh,
)
from main.models import MusicShow
from main.results.calendar import KST
from main.wikipedia import MIN_YEAR, WikipediaImporter

SYNC_LOCK_ID = 543677702501096823


@contextmanager
def wikipedia_sync_lock():
    if connection.vendor != "postgresql":
        yield
        return

    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [SYNC_LOCK_ID])
        acquired = bool(cursor.fetchone()[0])
    if not acquired:
        raise CommandError("Another Wikipedia synchronization is already running")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [SYNC_LOCK_ID])


class Command(BaseCommand):
    help = "Synchronize music show wins from revisioned Wikipedia pages."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reviewed-revision",
            help="Approve a reviewed historical revision for one show and year.",
        )
        parser.add_argument(
            "--skip-cache-refresh",
            action="store_true",
            help="Skip frontend cache refresh for local catalogue preparation.",
        )
        parser.add_argument(
            "--year",
            dest="years",
            action="append",
            type=int,
            help=(
                "Year to synchronize; repeat for multiple years "
                "(default: current and previous)."
            ),
        )
        parser.add_argument(
            "--show",
            dest="shows",
            action="append",
            help=(
                "Active show slug to synchronize; repeat for multiple shows "
                "(default: all active shows)."
            ),
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Fetch and validate pages without writing any database records.",
        )
        parser.add_argument(
            "--format",
            choices=("text", "json"),
            default="text",
            help="Report format (default: text). JSON is written to stdout only.",
        )
        parser.add_argument(
            "--strict",
            action="store_true",
            help=(
                "Exit unsuccessfully when reconciliation work remains, including "
                "additions, conflicts, missing legacy wins or unapproved pages."
            ),
        )

    def handle(self, *args, **options):
        years = options.get("years")
        if not years:
            current_year = timezone.localdate(timezone=KST).year
            years = [current_year - 1, current_year]
        years = sorted(set(years))
        if any(year < MIN_YEAR for year in years):
            raise CommandError(f"Years before {MIN_YEAR} are not supported")

        active_slugs = set(
            MusicShow.objects.filter(active=True).values_list("slug", flat=True)
        )
        explicit_shows = options.get("shows")
        shows = explicit_shows or sorted(active_slugs)
        shows = sorted(set(shows))
        available_slugs = set(MusicShow.objects.values_list("slug", flat=True))
        unknown = sorted(set(shows) - available_slugs)
        if unknown:
            raise CommandError("Unknown show slug(s): " + ", ".join(unknown))

        review = options["reviewed_revision"]
        if review and (len(shows) != 1 or len(years) != 1 or not review.isdecimal()):
            raise CommandError("Specify one show, year and numeric reviewed revision.")
        with wikipedia_sync_lock():
            summary = WikipediaImporter().sync(
                shows=shows,
                years=years,
                dry_run=options["dry_run"],
                **({"reviewed_revision": review} if review else {}),
            )
        if not options["dry_run"] and not options["skip_cache_refresh"]:
            try:
                if summary.wins_added:
                    request_refresh()
                flush_refresh(invalidate_public_archive_cache)
            except CacheInvalidationError as exc:
                raise CommandError(str(exc)) from exc
        if options["format"] == "json":
            self.stdout.write(json.dumps(summary.as_dict(), ensure_ascii=False))
        else:
            mode = "Dry run" if options["dry_run"] else "Sync"
            self.stdout.write(
                f"{mode}: {summary.pages_processed} pages, "
                f"{summary.wins_added} wins added, "
                f"{summary.conflicts_found} conflicts, "
                f"{summary.missing_legacy} missing legacy wins, "
                f"{summary.unapproved_pages} unapproved pages."
            )
            for report in summary.page_reports:
                details = (
                    f"{report.show}/{report.year}: {report.status}; "
                    f"page={report.page_title!r}; revision={report.revision or '-'}; "
                    f"source_rows={report.source_rows}; "
                    f"exact_matches={report.exact_matches}; "
                    f"additions={report.additions}; "
                    f"conflicts={report.conflicts}; "
                    f"missing_legacy={report.missing_legacy}; "
                    f"episodes={report.episodes}; "
                    f"episodes_changed={report.episodes_changed}; "
                    f"pending={report.pending}"
                )
                if report.failure:
                    details += f"; failure={report.failure}"
                self.stdout.write(details)
                for candidate in report.addition_candidates:
                    self.stdout.write(
                        "  addition: "
                        f"{candidate['date']} | {candidate['artist']} | "
                        f"{candidate['song']}"
                    )
                for candidate in report.conflict_candidates:
                    existing = "; ".join(
                        f"{item['artist']} | {item['song']}"
                        for item in candidate["existing"]
                    )
                    self.stdout.write(
                        "  conflict: "
                        f"{candidate['date']} | incoming "
                        f"{candidate['incoming']['artist']} | "
                        f"{candidate['incoming']['song']} | existing {existing}"
                    )
                for candidate in report.missing_legacy_candidates:
                    self.stdout.write(
                        "  missing legacy: "
                        f"{candidate['date']} | {candidate['artist']} | "
                        f"{candidate['song']}"
                    )

        if summary.failures:
            raise CommandError(
                "Wikipedia source failures: " + " | ".join(summary.failures)
            )
        if options["strict"] and (
            summary.wins_added
            or summary.conflicts_found
            or summary.missing_legacy
            or summary.unapproved_pages
            or any(p.pending for p in summary.page_reports)
        ):
            raise CommandError(
                "Strict reconciliation failed: additions, conflicts or missing "
                "legacy wins remain."
            )
