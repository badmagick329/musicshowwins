from __future__ import annotations

import time

from django.db.models import F
from rest_framework.throttling import BaseThrottle

from .models import PublicReadBudget


class PublicReadThrottle(BaseThrottle):
    public_read_limit = 600
    public_read_window_seconds = 60

    def allow_request(self, request, view):
        if request.headers.get("X-KpopWins-Public-Read") != "1":
            return True
        now = time.time()
        window = int(now // self.public_read_window_seconds)
        self.public_retry_after = max(
            1, (window + 1) * self.public_read_window_seconds - now
        )
        budgets = PublicReadBudget.objects
        budgets.get_or_create(scope="frontend", defaults={"window": window})
        # Conditional updates make both rollover and reservation atomic in
        # PostgreSQL. A delayed old request cannot reset a newer window.
        budgets.filter(scope="frontend", window__lt=window).update(
            window=window, count=0
        )
        return bool(
            budgets.filter(
                scope="frontend", window=window, count__lt=self.public_read_limit
            ).update(count=F("count") + 1)
        )

    def wait(self):
        return self.public_retry_after
