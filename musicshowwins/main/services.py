"""Shared read-only queries used by the API and the temporary HTML UI."""

from __future__ import annotations

from datetime import date

from django.db.models import (
    BooleanField,
    Case,
    Count,
    Exists,
    F,
    Max,
    Min,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
    Value,
    When,
    Window,
)
from django.db.models.functions import DenseRank

from .models import Artist, ArtistAlias, MusicShow, Song, Win, WinMoment, WinReference


def artist_name_query(value: str, *, prefix: str = "", lookup: str = "icontains") -> Q:
    """Match aliases without multiplying wins through a reverse-relation join."""
    aliases = ArtistAlias.objects.filter(**{f"alias__{lookup}": value})
    return Q(**{f"{prefix}name__{lookup}": value}) | Q(
        **{f"{prefix}pk__in": aliases.values("artist_id")}
    )


def _show_query(value: str, prefix: str = "") -> Q:
    field = f"{prefix}show"
    if value.isdecimal():
        return Q(**{f"{field}__id": int(value)})
    return Q(**{f"{field}__slug__iexact": value}) | Q(
        **{f"{field}__name__iexact": value}
    )


def _artist_query(value: str, prefix: str = "") -> Q:
    field = f"{prefix}song__artist"
    if value.isdecimal():
        return Q(**{f"{field}__id": int(value)})
    return artist_name_query(value, prefix=f"{field}__", lookup="iexact")


def _song_query(value: str, prefix: str = "") -> Q:
    field = f"{prefix}song"
    if value.isdecimal():
        return Q(**{f"{field}__id": int(value)})
    return Q(**{f"{field}__title__iexact": value})


def win_filters(
    *,
    search: str = "",
    artist: str = "",
    song: str = "",
    show: str = "",
    year: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    prefix: str = "",
) -> Q:
    """Keep collection filters and aggregate counts scoped to the same wins."""
    query = Q()
    if search:
        query &= (
            Q(**{f"{prefix}song__title__icontains": search})
            | artist_name_query(search, prefix=f"{prefix}song__artist__")
            | Q(**{f"{prefix}show__name__icontains": search})
        )
    if artist:
        query &= _artist_query(artist, prefix)
    if song:
        query &= _song_query(song, prefix)
    if show:
        query &= _show_query(show, prefix)
    if year is not None:
        query &= Q(**{f"{prefix}date__year": year})
    if date_from is not None:
        query &= Q(**{f"{prefix}date__gte": date_from})
    if date_to is not None:
        query &= Q(**{f"{prefix}date__lte": date_to})
    return query


def _public_moments():
    return WinMoment.objects.filter(
        status=WinMoment.Status.PUBLISHED,
        citations__reference_type=WinReference.ReferenceType.ARTICLE,
        citations__status=WinReference.Status.ACTIVE,
    )


def wins_queryset(*, with_song_totals: bool = False, **filters):
    public_moments = (
        _public_moments()
        .distinct()
        .prefetch_related(
            Prefetch(
                "citations",
                queryset=WinReference.objects.filter(
                    reference_type=WinReference.ReferenceType.ARTICLE,
                    status=WinReference.Status.ACTIVE,
                ).order_by("pk"),
                to_attr="active_citations",
            )
        )
    )
    queryset = Win.objects.select_related("show", "result").prefetch_related(
        Prefetch(
            "references",
            queryset=WinReference.objects.filter(
                status=WinReference.Status.ACTIVE
            ).order_by("pk"),
            to_attr="active_references",
        ),
        Prefetch("moment", queryset=public_moments, to_attr="public_moment"),
    )
    if with_song_totals:
        songs = all_songs_queryset()
        queryset = queryset.prefetch_related(Prefetch("song", queryset=songs))
    else:
        queryset = queryset.select_related("song__artist")
    return queryset.filter(win_filters(**filters))


def _win_ordinal(**same):
    earlier = Q(date__lt=OuterRef("date")) | Q(
        date=OuterRef("date"), pk__lte=OuterRef("pk")
    )
    return Subquery(
        Win.objects.filter(
            earlier, **{field: OuterRef(ref) for field, ref in same.items()}
        )
        .order_by()
        .values(*same)
        .annotate(n=Count("pk"))
        .values("n")
    )


def with_milestones(queryset):
    """Number each win within its song, song/show and artist across the whole catalogue.

    Correlated subqueries rather than window functions: a window would number only
    the rows left after list filters such as ``show=`` or ``artist=``.
    """
    return queryset.annotate(
        song_win_number=_win_ordinal(song_id="song_id"),
        song_show_win_number=_win_ordinal(song_id="song_id", show_id="show_id"),
        artist_win_number=_win_ordinal(song__artist_id="song__artist_id"),
    )


def all_artists_queryset(**filters):
    query = win_filters(**filters, prefix="songs__wins__")
    return Artist.objects.annotate(
        total_wins=Count("songs__wins", filter=query, distinct=True),
        winning_songs=Count(
            "songs",
            filter=query & Q(songs__wins__isnull=False),
            distinct=True,
        ),
        latest_win_date=Max("songs__wins__date", filter=query),
    ).order_by("name")


def all_songs_queryset(**filters):
    query = win_filters(**filters, prefix="wins__")
    return (
        Song.objects.select_related("artist")
        .annotate(
            total_wins=Count("wins", filter=query, distinct=True),
            latest_win_date=Max("wins__date", filter=query),
            winning_shows=Count("wins__show", filter=query, distinct=True),
        )
        .order_by("title", "artist__name")
    )


# Google demoted the whole site in September 2026 when most indexed pages were one
# or two Wikipedia table rows in a template. Only pages with more than that are
# offered to search engines; the rest stay browsable but noindex. Thresholds and
# evidence: .ignore/docs/decisions/2026-09-29-search-index-quality.md.
SONG_INDEX_MIN_WINS = 3
ARTIST_INDEX_MIN_WINS = 2


def _indexable(min_wins: int, moment_owner: str) -> Case:
    has_moment = Exists(_public_moments().filter(**{moment_owner: OuterRef("pk")}))
    return Case(
        When(Q(total_wins__gte=min_wins) | has_moment, then=Value(True)),
        default=Value(False),
        output_field=BooleanField(),
    )


def indexable_artists_queryset():
    return all_artists_queryset().annotate(
        indexable=_indexable(ARTIST_INDEX_MIN_WINS, "win__song__artist")
    )


def indexable_songs_queryset():
    return all_songs_queryset().annotate(
        indexable=_indexable(SONG_INDEX_MIN_WINS, "win__song")
    )


def show_queryset(search: str = ""):
    latest_win = Win.objects.filter(show=OuterRef("pk")).order_by("-date", "-pk")
    query = MusicShow.objects.annotate(
        total_wins=Count("wins", distinct=True),
        first_win_date=Min("wins__date"),
        latest_win_date=Max("wins__date"),
        latest_win_id=Subquery(latest_win.values("id")[:1]),
        latest_win_song_id=Subquery(latest_win.values("song_id")[:1]),
        latest_win_song_title=Subquery(latest_win.values("song__title")[:1]),
        latest_win_artist_id=Subquery(latest_win.values("song__artist_id")[:1]),
        latest_win_artist_name=Subquery(latest_win.values("song__artist__name")[:1]),
        latest_win_artist_slug=Subquery(latest_win.values("song__artist__slug")[:1]),
    )
    if search:
        query = query.filter(Q(name__icontains=search) | Q(slug__icontains=search))
    return query.order_by("name")


def leaderboard_queryset(
    kind: str,
    *,
    year: int | None = None,
    show: str = "",
    date_from: date | None = None,
    date_to: date | None = None,
):
    filters = {"year": year, "show": show, "date_from": date_from, "date_to": date_to}
    filters = {key: value for key, value in filters.items() if value not in (None, "")}
    if kind == "artists":
        query = win_filters(**filters, prefix="songs__wins__")
        base = Artist.objects.annotate(
            wins=Count("songs__wins", filter=query, distinct=True)
        ).filter(wins__gt=0)
    else:
        query = win_filters(**filters, prefix="wins__")
        base = (
            Song.objects.select_related("artist")
            .annotate(win_count=Count("wins", filter=query, distinct=True))
            .filter(win_count__gt=0)
        )
    return base.annotate(
        rank=Window(
            expression=DenseRank(),
            order_by=F("wins" if kind == "artists" else "win_count").desc(),
        )
    ).order_by(
        "-wins" if kind == "artists" else "-win_count",
        "name" if kind == "artists" else "title",
        "pk",
    )
