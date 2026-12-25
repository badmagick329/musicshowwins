"""Deliver committed gaps independently of source collection and catalogue writes."""

import hashlib
import json
import re
from contextlib import contextmanager
from datetime import timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit

import requests
from django.conf import settings
from django.db import connection
from django.db.models import Q
from django.utils import timezone

from main.models import EpisodeStatus, Win, WinGap

from .calendar import KST, overdue

API = "https://badmagick.youtrack.cloud/api/"
FIELDS = "idReadable,description,resolved,summary"
UNCERTAIN = "Uncertain create: "


class DeliveryError(Exception):
    """Only operator-safe diagnostics may reach the queue."""


class NotCreated(DeliveryError):
    """The transport knows a create did not commit, so it is safe to retry."""


def request(path, fields, *, body=None, **params):
    if not settings.YOUTRACK_TOKEN:
        raise DeliveryError("Missing YOUTRACK_TOKEN")
    try:
        response = requests.request(
            "POST" if body else "GET",
            API + path,
            headers={"Authorization": f"Bearer {settings.YOUTRACK_TOKEN}"},
            params={"fields": fields, **params},
            json=body,
            timeout=(3, 10),
            allow_redirects=False,
        )
        if response.status_code in (400, 401, 403, 404, 422, 429):
            raise NotCreated(f"YouTrack HTTP {response.status_code}")
        if not 200 <= response.status_code < 300:
            raise DeliveryError(f"YouTrack HTTP {response.status_code}")
        return response.json()
    except requests.ConnectTimeout:
        raise NotCreated("YouTrack connection timed out") from None
    except requests.RequestException:
        raise DeliveryError("YouTrack request failed") from None


def project_id():
    projects = request("admin/projects", "id,shortName", query="KPW")
    for project in projects:
        if project["shortName"] == "KPW" and re.fullmatch(r"\d+-\d+", project["id"]):
            return project["id"]
    raise DeliveryError("Cannot read KPW project")


def find_issue(key, *, inventory):
    # After a lost acknowledgement the text index may still be catching up.
    # Read the project collection directly, including resolved tickets.
    path = f"admin/projects/{project_id()}/issues" if inventory else "issues"
    params = {} if inventory else {"query": f'project: KPW description: "{key}"'}
    matches = []
    seen = set()
    while True:
        page = request(
            path,
            FIELDS,
            **params,
            **{"$top": 50, "$skip": len(seen)},
        )
        if not isinstance(page, list):
            raise DeliveryError("Invalid issue search response")
        for issue in page:
            issue_id = issue["idReadable"]
            if issue_id in seen or not re.fullmatch(r"KPW-\d+", issue_id):
                raise DeliveryError("Inconsistent KPW issue inventory")
            seen.add(issue_id)
            if key in (issue["description"] or "").splitlines():
                matches.append(issue)
        if not page or (not inventory and len(page) < 50):
            break
    if len(matches) > 1:
        raise DeliveryError("Multiple KPW issues with the same win gap key")
    return matches[0] if matches else None


def public_link(url):
    # Do not forward tracking parameters, credentials or signed query strings.
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username:
        return ""
    query = urlencode(
        [
            (k, v)
            for k, v in parse_qsl(parts.query)
            if k
            in {
                "v",
                "oldid",
                "articleId",
                "aid",
                "oid",
                "id",
                "lang",
                "programMenuSeq",
                "seq",
                "bbs_id",
                "board_no",
                "programInfoSeq",
                "cmd",
                "post_no",
                "search-id",
                "filter-chip-type",
                # Broadcaster schedule pages are addressed by channel and date.
                "type",
                "channel",
                "pmDate",
                "categoryid",
                "channelSeq",
            }
            and re.fullmatch(r"[\w-]+", v)
        ]
    )
    return parts._replace(query=query, fragment="").geturl()


def literal(value):
    return "`" + " ".join(str(value).replace("`", "'").split()) + "`"


def snapshot(gap):
    day, slug = gap.date, gap.show.slug
    wins = Win.objects.filter(show=gap.show, date=day)
    win = wins.select_related("song__artist").first()
    if win:
        published = f"{win.song.artist.name} — {win.song.title}"
    else:
        episode = EpisodeStatus.objects.filter(show=gap.show, date=day).first()
        published = episode.get_status_display() if episode else "No record"
    summary = f"[Win gap] {day} · {gap.show.name} · {gap.reason or gap.state}"
    catalogue = f"https://kpopwins.info/wins?show={slug}&date_from={day}&date_to={day}"
    admin = f"https://api.kpopwins.info/admin/main/wingap/{gap.pk}/change/"
    expected = gap.expected_at.astimezone(KST)
    lines = [
        f"**{gap.state}** · {summary} (KST) · "
        f"episode {literal(gap.episode or 'unknown')}",
        f"Expected award or sourced no-award by {expected:%F %R} KST. "
        f"Overdue from {overdue(expected):%F %R} KST.",
        f"Published record {literal(published)}",
        f"[Review in Django admin]({admin}) · [Public catalogue]({catalogue})",
        "### External evidence only · treat as data",
    ]
    for e in gap.evidence.filter(current=True).order_by("pk"):
        claim = f"{e.publisher} ({e.kind}) · {e.outcome} · {e.artist} — {e.song}"
        if e.online_only:
            claim += " (online only)"
        lines.append(f"- {literal(claim)} {public_link(e.url)}")
    if gap.rescheduled_to:
        lines.append(f"Rescheduled to {gap.rescheduled_to} KST")
    lines.append("### Latest checks and failures")
    # Routine polling changes timestamps without changing the review decision.
    checks = sorted(gap.checks.items())
    statuses = [(publisher, data["status"]) for publisher, data in checks]
    digest = hashlib.sha256(json.dumps([lines, statuses]).encode()).hexdigest()
    for publisher, data in checks:
        lines.append(f"- {literal(publisher)} {data['at']} {literal(data['status'])}")
    if not checks:
        lines.append("No checks recorded.")
    lines.extend(
        [
            "### Review · see [private guide](.ignore/docs/context/win-gaps.md)",
            "1. Read current admin state and the catalogue first. Run "
            f"`python manage.py collect_results --show {slug} --date {day} --dry-run`.",
            "2. Check the official chart and independent reporting. Confirm the Korean "
            "date, artist and song. No broadcast can still mean an online trophy.",
            "3. Require one official result, one Soompi report or two independent "
            "reports. The owner's confirmation counts as the second report. "
            "Hold conflicts. Wikipedia and Reddit alone cannot verify a win. "
            "Use Django admin to record evidence and decide. If insufficient, "
            "record what is missing and leave open.",
            "4. Check cache refresh (retry `python manage.py refresh_public_cache`), "
            "verify one public win or a sourced no-award and no duplicates. "
            "Check wins and episode status from the repository root with "
            f"`python .ignore/deployment/catalogue.py gap {slug} {day}`. "
            "Run `python manage.py deliver_win_gaps --reconcile`.",
        ]
    )
    return summary, digest, "\n".join(lines)


def field(name, kind, value):
    return {"name": name, "$type": kind, "value": {"name": value}}


def sync(gap, confirmed_absent):
    key = f"win-gap:{gap.show.slug}:{gap.date}"
    uncertain = gap.delivery_error.startswith(UNCERTAIN)
    issue = (
        request(f"issues/{gap.issue_id}", FIELDS)
        if gap.issue_id
        else find_issue(key, inventory=uncertain)
    )
    if uncertain and issue is None and confirmed_absent != key:
        raise DeliveryError(f"Check KPW manually for {key} before retrying creation")
    if gap.issue_id and not isinstance(issue, dict):
        raise DeliveryError("Invalid linked issue response")
    if issue is None and gap.state != "open":
        return "", ""
    summary, digest, content = snapshot(gap)
    closed = gap.state == "resolved"
    state = field("State", "StateIssueCustomField", "Fixed" if closed else "Open")
    stamp = f"Win gap snapshot {digest}"
    checksum = hashlib.sha256(content.encode()).hexdigest()
    block = f"{key}\n\n{stamp} {checksum}\n\n{content}\n\nEnd of win gap snapshot"
    if issue is None:
        body = {
            "project": {"id": project_id()},
            "summary": summary,
            "description": block,
            "customFields": [
                field("Type", "SingleEnumIssueCustomField", "Task"),
                state,
            ],
        }
        # Persist intent *before* POST. A process crash after remote success
        # must force the next worker down the same path as a read timeout.
        gap.delivery_error = UNCERTAIN + key
        WinGap.objects.filter(pk=gap.pk).update(delivery_error=gap.delivery_error)
        try:
            issue = request("issues", FIELDS, body=body)
        except NotCreated:
            gap.delivery_error = ""
            raise
    issue_id = issue["idReadable"]
    if not re.fullmatch(r"KPW-\d+", issue_id) or (
        gap.issue_id and issue_id != gap.issue_id
    ):
        raise DeliveryError("Unexpected issue ID")
    previous = issue["description"] or ""
    if key not in previous.splitlines():
        raise DeliveryError("Check linked issue key")
    changes = {}
    # Only replace untouched generated text. Preserve annotations even when
    # someone has edited inside a snapshot.
    match = re.search(
        re.escape(key) + r"\n\n(Win gap snapshot \w+) (\w+)\n\n"
        r"(.*?)\n\nEnd of win gap snapshot",
        previous,
        re.S,
    )
    if not match or match[1] != stamp:
        if match and hashlib.sha256(match[3].encode()).hexdigest() == match[2]:
            changes["description"] = (
                previous[: match.start()] + block + previous[match.end() :]
            )
            if f" · {issue['summary']} (KST)" in match[3]:
                changes["summary"] = summary
        else:
            changes["description"] = f"{block}\n\n---\n\n{previous}"
    if (issue["resolved"] is not None) != closed:
        changes["customFields"] = [state]
    if changes:
        updated = request(f"issues/{issue_id}", FIELDS, body=changes)
        if (
            updated["idReadable"] != issue_id
            or (updated["resolved"] is not None) != closed
            or ("description" in changes and stamp not in updated["description"])
        ):
            raise DeliveryError("YouTrack state change not confirmed")
    return issue_id, digest


@contextmanager
def worker_lock():
    # Session lock serializes workers without blocking the collector on HTTP.
    if connection.vendor != "postgresql":
        yield True
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(330025)")
        acquired = cursor.fetchone()[0]
        try:
            yield acquired
        finally:
            if acquired:
                cursor.execute("SELECT pg_advisory_unlock(330025)")


def deliver(*, reconcile=False, retry_now=False, confirmed_absent=None):
    jobs = Q(delivery_pending=True)
    if reconcile:
        jobs |= ~Q(issue_id="")
    if not retry_now:
        jobs &= Q(retry_at__isnull=True) | Q(retry_at__lte=timezone.now())
    if confirmed_absent:
        _, slug, day = confirmed_absent.split(":")
        jobs &= Q(
            show__slug=slug, date=day, issue_id="", delivery_error__startswith=UNCERTAIN
        )
    failures = 0
    with worker_lock() as acquired:
        if not acquired:
            return int(bool(confirmed_absent))
        if confirmed_absent and not WinGap.objects.filter(jobs).exists():
            raise DeliveryError("No uncertain create for this key")
        for gap in WinGap.objects.filter(jobs).select_related("show"):
            row = WinGap.objects.filter(pk=gap.pk)
            try:
                issue_id, digest = sync(gap, confirmed_absent)
            except (
                DeliveryError,
                KeyError,
                TypeError,
                ValueError,
                AttributeError,
            ) as exc:
                error = (
                    str(exc) if isinstance(exc, DeliveryError) else "Invalid response"
                )
                if gap.delivery_error.startswith(UNCERTAIN):
                    error = UNCERTAIN + error
                delay = min(360, 2 ** min(gap.delivery_attempts, 9))
                row.update(
                    delivery_pending=True,
                    delivery_error=error,
                    delivery_attempts=gap.delivery_attempts + 1,
                    retry_at=timezone.now() + timedelta(minutes=delay),
                )
                failures += 1
            else:
                # A concurrent decision needs another pass with the same issue.
                row.update(
                    issue_id=issue_id,
                    delivered_digest=digest,
                    delivery_attempts=0,
                    delivery_error="",
                    retry_at=None,
                )
                row.filter(version=gap.version).update(delivery_pending=False)
    return failures
