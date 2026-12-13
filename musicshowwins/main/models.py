from __future__ import annotations

import re
import unicodedata

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import m2m_changed
from django.dispatch import receiver
from django.utils.text import slugify


def normalize_text(value: str) -> str:
    """Normalize display text without changing the credited name itself."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value or "")).strip()


def normalize_key(value: str) -> str:
    return normalize_text(value).casefold()


class MusicShow(models.Model):
    slug = models.SlugField(max_length=80, unique=True)
    name = models.CharField(max_length=100)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ("name",)

    def save(self, *args, **kwargs):
        self.slug = normalize_key(self.slug).replace(" ", "-")
        self.name = normalize_text(self.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


def unique_artist_slug(name: str, exclude_pk: int | None = None) -> str:
    base = slugify(name) or "artist"
    # A purely numeric slug would be read as a legacy artist ID.
    if base.isdigit():
        base = f"{base}-artist"
    slug, suffix = base, 2
    while Artist.objects.filter(slug=slug).exclude(pk=exclude_pk).exists():
        slug, suffix = f"{base}-{suffix}", suffix + 1
    return slug


class Artist(models.Model):
    name = models.CharField(max_length=200)
    identity_key = models.CharField(max_length=200, unique=True, editable=False)
    # Public URLs use the slug; it is assigned once and kept when the name is
    # corrected so shared links keep working.
    slug = models.SlugField(max_length=220, unique=True)
    # "YYYY", "YYYY-MM" or "YYYY-MM-DD": sources often give only the year.
    # Owned by data/artist_debuts.json; decides whether the earliest recorded
    # win can be called the career first (catalogue coverage starts in 2014).
    debut = models.CharField(max_length=10, blank=True, editable=False)
    # A group member's solo debut, so pages don't imply it was the first release.
    debut_solo = models.BooleanField(default=False, editable=False)

    class Meta:
        ordering = ("name",)

    def save(self, *args, **kwargs):
        self.name = normalize_text(self.name)
        self.identity_key = normalize_key(self.name)
        if not self.slug:
            self.slug = unique_artist_slug(self.name, exclude_pk=self.pk)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class ArtistAlias(models.Model):
    alias = models.CharField(max_length=200)
    normalized_name = models.CharField(max_length=200, editable=False)
    artist = models.ForeignKey(Artist, on_delete=models.CASCADE, related_name="aliases")

    class Meta:
        ordering = ("alias",)
        constraints = [
            models.UniqueConstraint(
                fields=("normalized_name",), name="unique_artist_alias_normalized_name"
            ),
        ]

    def save(self, *args, **kwargs):
        self.alias = normalize_text(self.alias)
        self.normalized_name = normalize_key(self.alias)
        super().save(*args, **kwargs)

    @property
    def name(self) -> str:
        return self.alias

    def __str__(self):
        return f"{self.alias} → {self.artist.name}"


class RetiredArtistSlug(models.Model):
    """A merged-away artist page's slug, kept so its links reach the merged page."""

    slug = models.SlugField(max_length=220, unique=True)
    artist = models.ForeignKey(
        Artist, on_delete=models.CASCADE, related_name="retired_slugs"
    )

    class Meta:
        ordering = ("slug",)

    def __str__(self):
        return f"{self.slug} → {self.artist.slug}"


class Song(models.Model):
    artist = models.ForeignKey(Artist, on_delete=models.CASCADE, related_name="songs")
    title = models.CharField(max_length=300)
    normalized_title = models.CharField(max_length=300, editable=False)

    class Meta:
        ordering = ("title", "artist__name")
        constraints = [
            models.UniqueConstraint(
                fields=("artist", "normalized_title"),
                name="unique_song_artist_normalized_title",
            ),
        ]

    def save(self, *args, **kwargs):
        self.title = normalize_text(self.title)
        self.normalized_title = normalize_key(self.title)
        super().save(*args, **kwargs)

    @property
    def name(self) -> str:
        return self.title

    def __str__(self):
        return f"{self.artist.name} - {self.title}"


class Win(models.Model):
    class SourceType(models.TextChoices):
        LEGACY = "legacy", "Legacy bootstrap"
        WIKIPEDIA = "wikipedia", "Wikipedia"
        VERIFIED = "verified", "Verified result"

    show = models.ForeignKey(MusicShow, on_delete=models.CASCADE, related_name="wins")
    song = models.ForeignKey(Song, on_delete=models.CASCADE, related_name="wins")
    date = models.DateField()
    source_type = models.CharField(
        max_length=20, choices=SourceType.choices, default=SourceType.LEGACY
    )
    source_page = models.ForeignKey(
        "SourcePage",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="wins",
    )
    source_revision = models.CharField(max_length=80, blank=True, null=True)
    # Winners often win weeks after promotions end, so no stage exists to link.
    # Null means unknown; the operator presence manifest fills it from lineups.
    performed = models.BooleanField(null=True, blank=True)
    online_only = models.BooleanField(default=False)

    class Meta:
        ordering = ("-date", "show__name", "song__title")
        constraints = [
            models.UniqueConstraint(
                fields=("show", "date"), name="unique_win_show_date"
            )
        ]
        indexes = [
            models.Index(fields=("date",), name="main_win_date_045318_idx"),
            models.Index(fields=("show", "date"), name="main_win_show_id_8a27fa_idx"),
        ]

    def __str__(self):
        return f"{self.show.name} - {self.song} - {self.date}"


class EpisodeStatus(models.Model):
    """A scheduled episode the source lists without a winner.

    Lets This week say why a day has no result instead of implying one is
    missing. A win on the same show and date always supersedes it.
    """

    LABEL_MAX_LENGTH = 200

    class Status(models.TextChoices):
        NOT_AIRED = "not_aired", "Not aired"
        SPECIAL = "special", "Special episode, no chart"
        NO_WINNER = "no_winner", "No winner announced"
        POSTPONED = "postponed", "Postponed"
        CANCELLED = "cancelled", "Cancelled without award"

    show = models.ForeignKey(
        MusicShow, on_delete=models.CASCADE, related_name="episode_statuses"
    )
    date = models.DateField()
    status = models.CharField(max_length=20, choices=Status.choices)
    # The source's own wording, kept for review; pages show only the status.
    label = models.CharField(max_length=LABEL_MAX_LENGTH, blank=True)
    source_page = models.ForeignKey(
        "SourcePage",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="episode_statuses",
    )
    source_revision = models.CharField(max_length=80, blank=True)

    class Meta:
        ordering = ("-date", "show__name")
        constraints = [
            models.UniqueConstraint(
                fields=("show", "date"), name="unique_episode_status_show_date"
            )
        ]

    def __str__(self):
        return f"{self.show.name} {self.date}: {self.get_status_display()}"


# YouTube channels run by the artists themselves, checked 2026-09-30. Their win clips
# are imported as unofficial (not a show's channel), but they are not fan-made and
# rarely vanish, so visitors see them labelled as the artist's own upload.
ARTIST_CHANNEL_IDS = frozenset(
    {
        "UCOmHUn--16B90oW2L6FRR3A",  # @BLACKPINK
        "UCzw-C7fNfs018R1FzIKnlaA",  # @BIGBANG
        "UCayQxFAoFCvGariuQCtHRGQ",  # @WINNER
        "UCWxCyZibDIWIrGIgP25mbfw",  # @iKON
    }
)


class WinReference(models.Model):
    class ReferenceType(models.TextChoices):
        VIDEO = "video", "Video"
        ARTICLE = "article", "Article"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        UNAVAILABLE = "unavailable", "Unavailable"
        WITHDRAWN = "withdrawn", "Withdrawn"

    win = models.ForeignKey(Win, on_delete=models.CASCADE, related_name="references")
    reference_type = models.CharField(max_length=20, choices=ReferenceType.choices)
    provider = models.CharField(max_length=80)
    external_id = models.CharField(max_length=255, blank=True)
    url = models.URLField(max_length=2048)
    title = models.CharField(max_length=500, blank=True)
    publisher_name = models.CharField(max_length=300, blank=True)
    publisher_external_id = models.CharField(max_length=255, blank=True)
    is_official = models.BooleanField(default=False)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.ACTIVE
    )
    published_at = models.DateTimeField(null=True, blank=True)
    discovered_at = models.DateTimeField(auto_now_add=True)
    last_verified_at = models.DateTimeField(null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("win__date", "provider", "external_id", "url")
        constraints = [
            models.UniqueConstraint(
                fields=("win", "url"), name="unique_win_reference_url"
            ),
            models.UniqueConstraint(
                fields=("win", "provider", "external_id"),
                condition=~models.Q(external_id=""),
                name="unique_win_reference_provider_external_id",
            ),
        ]
        indexes = [
            models.Index(fields=("win", "status"), name="main_winref_win_status_idx"),
            models.Index(
                fields=("reference_type", "provider"),
                name="main_winref_type_provider_idx",
            ),
            models.Index(
                fields=("provider", "external_id"),
                name="main_winref_provider_ext_idx",
            ),
        ]

    def __str__(self):
        return self.title or self.url

    @property
    def artist_channel(self):
        return self.publisher_external_id in ARTIST_CHANNEL_IDS


class WinMoment(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"

    win = models.OneToOneField(Win, on_delete=models.CASCADE, related_name="moment")
    heading = models.CharField(max_length=300)
    body = models.TextField()
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.DRAFT
    )
    citations = models.ManyToManyField(WinReference, related_name="moments", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("win__date", "pk")

    def clean(self):
        super().clean()
        if not self.pk:
            return
        citations = self.citations.all()
        if citations.exclude(win_id=self.win_id).exists():
            raise ValidationError(
                {"citations": "Every citation must belong to this win."}
            )

    def __str__(self):
        return self.heading


class SourcePage(models.Model):
    show = models.ForeignKey(
        MusicShow, on_delete=models.CASCADE, related_name="source_pages"
    )
    year = models.PositiveSmallIntegerField()
    page_title = models.CharField(max_length=255)
    latest_revision = models.CharField(max_length=80, blank=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-year", "show__name")
        constraints = [
            models.UniqueConstraint(
                fields=("show", "year"), name="unique_source_page_show_year"
            )
        ]

    def __str__(self):
        return f"{self.show.name} ({self.year})"


class SourceApproval(models.Model):
    """Annual page review allows reconciliation and reviewed history."""

    show = models.ForeignKey(
        MusicShow, on_delete=models.CASCADE, related_name="source_approvals"
    )
    year = models.PositiveSmallIntegerField()
    approved = models.BooleanField(default=False)
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.CharField(max_length=150, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ("-year", "show__name")
        constraints = [
            models.UniqueConstraint(
                fields=("show", "year"), name="unique_source_approval_show_year"
            )
        ]

    def __str__(self):
        state = "approved" if self.approved else "revoked"
        return f"{self.show.name} ({self.year}) — {state}"


class ImportRun(models.Model):
    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.RUNNING
    )
    requested_shows = models.JSONField(default=list)
    requested_years = models.JSONField(default=list)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    wins_added = models.PositiveIntegerField(default=0)
    conflicts_found = models.PositiveIntegerField(default=0)
    pages_processed = models.PositiveIntegerField(default=0)
    failure_summary = models.TextField(blank=True)

    class Meta:
        ordering = ("-started_at",)

    def __str__(self):
        return f"Import {self.pk} ({self.status})"


class ImportIssue(models.Model):
    class IssueType(models.TextChoices):
        CONFLICT = "conflict", "Winner conflict"
        INVALID_SOURCE = "invalid_source", "Invalid source"
        MISSING_WIN = "missing_win", "Missing historical win"
        FETCH_ERROR = "fetch_error", "Fetch error"
        LEGACY_DISCREPANCY = "legacy_discrepancy", "Legacy discrepancy"
        LEGACY_UNDATED = "legacy_undated", "Legacy undated aggregate"

    class Resolution(models.TextChoices):
        OPEN = "open", "Open"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"

    import_run = models.ForeignKey(
        ImportRun,
        on_delete=models.CASCADE,
        related_name="issues",
        null=True,
        blank=True,
    )
    source_page = models.ForeignKey(
        SourcePage,
        on_delete=models.CASCADE,
        related_name="issues",
        null=True,
        blank=True,
    )
    issue_type = models.CharField(max_length=30, choices=IssueType.choices)
    candidate = models.JSONField(default=dict)
    resolution = models.CharField(
        max_length=20, choices=Resolution.choices, default=Resolution.OPEN
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at",)

    def __str__(self):
        return f"{self.get_issue_type_display()} ({self.resolution})"


class WinGap(models.Model):
    """Keep the same date and ticket through pending, resolved and reopened states."""

    show = models.ForeignKey(MusicShow, on_delete=models.PROTECT)
    date = models.DateField()
    expected_at = models.DateTimeField()
    episode = models.CharField(max_length=80, blank=True)
    rescheduled_to = models.DateField(null=True, blank=True)
    state = models.CharField(max_length=20, default="pending")
    reason = models.CharField(max_length=100, blank=True)
    checks = models.JSONField(default=dict)
    last_checked = models.DateTimeField(null=True)
    last_success = models.DateTimeField(null=True)
    version = models.PositiveIntegerField(default=0)
    reviewed = models.CharField(max_length=64, blank=True)
    win = models.OneToOneField(
        Win, on_delete=models.SET_NULL, null=True, related_name="result"
    )
    public_sources = models.JSONField(default=list)
    issue_id = models.CharField(max_length=40, blank=True)
    delivery_pending = models.BooleanField(default=False)
    delivery_error = models.CharField(max_length=200, blank=True)
    delivered_digest = models.CharField(max_length=64, blank=True)
    delivery_attempts = models.PositiveIntegerField(default=0)
    retry_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("show", "date"), name="unique_win_gap")
        ]
        ordering = ("-date", "show")

    def __str__(self):
        return f"{self.date} · {self.show} · {self.state}"


class ResultEvidence(models.Model):
    """An observation persists after a correction or withdrawal."""

    gap = models.ForeignKey(WinGap, on_delete=models.CASCADE, related_name="evidence")
    publisher = models.CharField(max_length=100)
    kind = models.CharField(max_length=20)
    origin = models.CharField(max_length=150, blank=True)
    url = models.URLField(max_length=1000)
    revision = models.CharField(max_length=80, blank=True)
    observed_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True)
    artist = models.CharField(max_length=200, blank=True)
    song = models.CharField(max_length=300, blank=True)
    outcome = models.CharField(max_length=20)
    online_only = models.BooleanField(default=False)
    matched_song = models.ForeignKey(Song, on_delete=models.SET_NULL, null=True)
    current = models.BooleanField(default=True)


class ResultDecision(models.Model):
    gap = models.ForeignKey(WinGap, on_delete=models.CASCADE, related_name="decisions")
    actor = models.CharField(max_length=150)
    at = models.DateTimeField(auto_now_add=True)
    prior = models.JSONField()
    decision = models.JSONField()
    reason = models.TextField()


class ArchiveRefresh(models.Model):
    """An outstanding refresh survives process failure after a catalogue commit."""

    requested_at = models.DateTimeField(auto_now=True)


@receiver(m2m_changed, sender=WinMoment.citations.through)
def validate_moment_citations(sender, instance, action, pk_set, model, **kwargs):
    """Enforce event identity from either side of the citation relationship."""
    if (
        action == "pre_add"
        and model.objects.filter(pk__in=pk_set).exclude(win_id=instance.win_id).exists()
    ):
        raise ValidationError(
            "Every citation must belong to the same win as the moment."
        )
