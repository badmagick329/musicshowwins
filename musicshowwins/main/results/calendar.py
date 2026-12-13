from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings

KST = ZoneInfo("Asia/Seoul")
LAUNCH = date(2026, 10, 19)
# The end of the usual broadcast is a polling estimate. Online awards can be late.
WINDOWS = {
    "show-k-pop": ("18:00", "19:10"),
    "the-show": ("18:00", "19:30"),
    "show-champion": ("17:00", "18:30"),
    "m-countdown": ("18:00", "20:00"),
    "music-bank": ("17:15", "18:45"),
    "music-core": ("15:20", "16:50"),
    "inkigayo": ("15:20", "16:50"),
}


def scheduled(slug, day):
    if day.weekday() != tuple(WINDOWS).index(slug) or day.year < 2014:
        return False
    if slug == "show-k-pop" and day < LAUNCH:
        return False
    if slug == "music-core" and date(2015, 11, 15) <= day <= date(2017, 4, 21):
        return False
    return True


def window(slug, day):
    start, end = settings.RESULT_WINDOWS.get(slug, WINDOWS[slug])
    return tuple(
        datetime.combine(day, time.fromisoformat(t), KST) for t in (start, end)
    )


def overdue(expected):
    return expected + timedelta(minutes=settings.RESULT_GRACE_MINUTES)


def actionable(day):
    start = settings.RESULT_CUTOVER
    return bool(start and day >= date.fromisoformat(start))
