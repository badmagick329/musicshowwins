import re
from datetime import date

from django.core.management.base import BaseCommand, CommandError

from main.results.delivery import DeliveryError, deliver


class Command(BaseCommand):
    help = "Deliver queued win gaps to YouTrack and optionally repair state drift."

    def add_arguments(self, parser):
        parser.add_argument("--reconcile", action="store_true")
        parser.add_argument("--retry-now", action="store_true")
        parser.add_argument(
            "--confirmed-absent",
            metavar="win-gap:show-slug:YYYY-MM-DD",
            help="Retry just this uncertain create after manually verifying absence "
            "in all KPW issues, including closed issues. Requires --retry-now.",
        )

    def handle(self, *, reconcile, retry_now, confirmed_absent, **options):
        if confirmed_absent is not None:
            if not retry_now or not re.fullmatch(
                r"win-gap:[a-z0-9-]+:\d{4}-\d{2}-\d{2}", confirmed_absent
            ):
                raise CommandError(
                    "Use --retry-now --confirmed-absent win-gap:show-slug:YYYY-MM-DD"
                )
            try:
                date.fromisoformat(confirmed_absent.split(":")[-1])
            except ValueError:
                raise CommandError("Invalid win gap date") from None
        try:
            failures = deliver(
                reconcile=reconcile,
                retry_now=retry_now,
                confirmed_absent=confirmed_absent,
            )
        except DeliveryError as exc:
            raise CommandError(str(exc)) from None
        if failures:
            raise CommandError(
                f"{failures} failed deliveries. Check win gaps in admin."
            )
