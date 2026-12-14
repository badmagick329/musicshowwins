from __future__ import annotations

from datetime import date

import requests
from django.conf import settings
from django.db.models import Q
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from main.models import EpisodeStatus, RetiredArtistSlug, WinGap
from main.services import (
    all_artists_queryset,
    all_songs_queryset,
    artist_name_query,
    indexable_artists_queryset,
    indexable_songs_queryset,
    leaderboard_queryset,
    show_queryset,
    wins_queryset,
    with_milestones,
)
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from .serializers import (
    ArtistDetailSerializer,
    ArtistLeaderboardSerializer,
    ArtistSerializer,
    CorrectionSerializer,
    EpisodeStatusSerializer,
    ShowSerializer,
    SitemapSerializer,
    SongDetailSerializer,
    SongLeaderboardSerializer,
    SongSerializer,
    WinSerializer,
)


class CorrectionThrottle(AnonRateThrottle):
    rate = "5/hour"


class Sitemap(APIView):
    permission_classes = [AllowAny]

    @extend_schema(
        responses=SitemapSerializer,
        description=(
            "Return every indexable artist and song URL source in one response."
        ),
    )
    def get(self, request):
        fields = ("id", "latest_win_date")
        artists = indexable_artists_queryset().filter(indexable=True)
        songs = indexable_songs_queryset().filter(indexable=True)
        data = {
            "artists": list(artists.values(*fields, "slug")),
            "songs": list(songs.values(*fields)),
        }
        # A shorter response can be a legitimate eligibility change. Give the
        # publisher a completeness check independent of yesterday's snapshot.
        counts = f"{len(data['artists'])},{len(data['songs'])}"
        return Response(data, headers={"X-Sitemap-Counts": counts})


def _integer(
    value: str | None,
    name: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int | None:
    if value in (None, ""):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise ValidationError({name: "Must be an integer."})
    if minimum is not None and result < minimum:
        raise ValidationError({name: f"Must be at least {minimum}."})
    if maximum is not None and result > maximum:
        raise ValidationError({name: f"Must be no greater than {maximum}."})
    return result


def _date(value: str | None, name: str) -> date | None:
    if value in (None, ""):
        return None
    try:
        result = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValidationError({name: "Use YYYY-MM-DD."})
    if result.isoformat() != value:
        raise ValidationError({name: "Use YYYY-MM-DD."})
    return result


def _year(value: str | None) -> int | None:
    return _integer(value, "year", minimum=1900, maximum=date.max.year)


def filters(request):
    params = request.query_params
    year = _year(params.get("year"))
    date_from = _date(params.get("date_from"), "date_from")
    date_to = _date(params.get("date_to"), "date_to")
    if year is not None and (date_from or date_to):
        raise ValidationError({"year": "Choose a year or a date range, not both."})
    if date_from and date_to and date_from > date_to:
        raise ValidationError({"date_range": "date_from cannot be after date_to."})
    return {
        "search": params.get("search", "").strip(),
        "artist": params.get("artist", "").strip(),
        "song": params.get("song", "").strip(),
        "show": params.get("show", "").strip(),
        "year": year,
        "date_from": date_from,
        "date_to": date_to,
    }


def ordered(queryset, request, allowed: set[str], default: str):
    value = request.query_params.get("ordering", default)
    parts = [part.strip() for part in value.split(",") if part.strip()]
    if not parts or any(part.removeprefix("-") not in allowed for part in parts):
        raise ValidationError(
            {"ordering": f"Allowed fields: {', '.join(sorted(allowed))}."}
        )
    # A unique tie-breaker keeps records on the same page across repeated requests.
    if not any(part.removeprefix("-") == "id" for part in parts):
        parts.append("id")
    return queryset.order_by(*parts)


class ShowList(generics.ListAPIView):
    serializer_class = ShowSerializer

    def get_queryset(self):
        return ordered(
            show_queryset(self.request.query_params.get("search", "").strip()),
            self.request,
            {"name", "slug", "id"},
            "name",
        )


class CorrectionCreate(APIView):
    parser_classes = [JSONParser]
    permission_classes = [AllowAny]
    throttle_classes = [CorrectionThrottle]

    @extend_schema(
        request=CorrectionSerializer,
        responses={202: None, 400: None, 503: None},
        description="Submit private feedback, suggestions, or corrections.",
    )
    def post(self, request):
        serializer = CorrectionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if data.get("website"):
            return Response(
                {"detail": "Report accepted."}, status=status.HTTP_202_ACCEPTED
            )

        webhook_url = settings.DISCORD_CORRECTIONS_WEBHOOK_URL
        if not webhook_url:
            return Response(
                {"detail": "Feedback is temporarily unavailable."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        fields = [{"name": "Feedback", "value": data["correction"]}]
        if data.get("page_or_record"):
            fields.append(
                {"name": "Related page or link", "value": data["page_or_record"]}
            )
        if data.get("supporting_source"):
            fields.append(
                {"name": "Supporting source", "value": data["supporting_source"]}
            )
        if data.get("contact"):
            fields.append({"name": "Contact", "value": data["contact"]})

        payload = {
            "username": "KpopWins feedback",
            "embeds": [{"title": "New feedback", "fields": fields}],
            "allowed_mentions": {"parse": []},
        }
        try:
            response = requests.post(webhook_url, json=payload, timeout=5)
            response.raise_for_status()
        except requests.RequestException:
            return Response(
                {"detail": "Feedback is temporarily unavailable."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response({"detail": "Report accepted."}, status=status.HTTP_202_ACCEPTED)


class ArtistList(generics.ListAPIView):
    serializer_class = ArtistSerializer

    def get_queryset(self):
        params = filters(self.request)
        query = all_artists_queryset(**params)
        if any(
            params[key] not in (None, "")
            for key in ("artist", "song", "show", "year", "date_from", "date_to")
        ):
            query = query.filter(total_wins__gt=0)
        if params["search"]:
            query = query.filter(artist_name_query(params["search"]))
        return ordered(
            query,
            self.request,
            {"name", "id", "total_wins"},
            "-total_wins,name",
        )


class ArtistDetail(generics.RetrieveAPIView):
    """Look artists up by slug, a retired slug, or the numeric ID older URLs carried."""

    serializer_class = ArtistDetailSerializer

    def get_queryset(self):
        return indexable_artists_queryset()

    def get_object(self):
        key = self.kwargs["key"]
        if key.isdigit():
            return get_object_or_404(self.get_queryset(), pk=int(key))
        artist = self.get_queryset().filter(slug=key).first()
        if artist is not None:
            return artist
        # A merged-away page's slug returns the merged artist, whose own slug
        # tells the frontend to redirect.
        retired = get_object_or_404(RetiredArtistSlug, slug=key)
        return get_object_or_404(self.get_queryset(), pk=retired.artist_id)


class SongList(generics.ListAPIView):
    serializer_class = SongSerializer

    def get_queryset(self):
        params = filters(self.request)
        query = all_songs_queryset(**params)
        if any(
            params[key] not in (None, "")
            for key in ("artist", "song", "show", "year", "date_from", "date_to")
        ):
            query = query.filter(total_wins__gt=0)
        if params["search"]:
            query = query.filter(
                Q(title__icontains=params["search"])
                | Q(artist__name__icontains=params["search"])
            )
        return ordered(
            query,
            self.request,
            {"title", "id", "total_wins", "artist__name"},
            "-total_wins,title,artist__name",
        )


class SongDetail(generics.RetrieveAPIView):
    serializer_class = SongDetailSerializer

    def get_queryset(self):
        return indexable_songs_queryset()


class WinList(generics.ListAPIView):
    serializer_class = WinSerializer

    def get_queryset(self):
        return ordered(
            with_milestones(
                wins_queryset(with_song_totals=True, **filters(self.request))
            ),
            self.request,
            {"date", "id", "show__name", "song__title", "song__artist__name"},
            "-date",
        )


class EpisodeStatusList(generics.ListAPIView):
    """Episodes without a winner in a short date range, for the This week view."""

    serializer_class = EpisodeStatusSerializer
    MAX_RANGE_DAYS = 31

    def get_queryset(self):
        params = self.request.query_params
        date_from = _date(params.get("date_from"), "date_from")
        date_to = _date(params.get("date_to"), "date_to")
        if date_from is None or date_to is None:
            raise ValidationError({"date_range": "date_from and date_to are required."})
        if date_from > date_to or (date_to - date_from).days > self.MAX_RANGE_DAYS:
            raise ValidationError(
                {"date_range": f"Use a range of at most {self.MAX_RANGE_DAYS} days."}
            )
        dates = (date_from, date_to)
        episodes = {
            (e.show_id, e.date): e
            for e in EpisodeStatus.objects.select_related("show").filter(
                date__range=dates
            )
        }
        for gap in WinGap.objects.select_related("show").filter(
            date__range=dates, win__isnull=True
        ):
            key = gap.show_id, gap.date
            if gap.state == "open" and gap.reason != "postponed without new date":
                episodes[key] = EpisodeStatus(
                    show=gap.show, date=gap.date, status="under_review"
                )
        return sorted(episodes.values(), key=lambda e: (e.date, e.show.slug))


class LeaderboardList(generics.ListAPIView):
    leaderboard_kind = "artists"

    def get_queryset(self):
        params = self.request.query_params
        year = _year(params.get("year"))
        date_from = _date(params.get("date_from"), "date_from")
        date_to = _date(params.get("date_to"), "date_to")
        if year is not None and (date_from or date_to):
            raise ValidationError({"year": "Choose a year or a date range, not both."})
        if date_from and date_to and date_from > date_to:
            raise ValidationError({"date_range": "date_from cannot be after date_to."})
        limit = _integer(params.get("limit"), "limit", minimum=1, maximum=1000)
        query = leaderboard_queryset(
            self.leaderboard_kind,
            year=year,
            show=params.get("show", "").strip(),
            date_from=date_from,
            date_to=date_to,
        )
        return query[:limit] if limit is not None else query


class ArtistLeaderboard(LeaderboardList):
    serializer_class = ArtistLeaderboardSerializer
    leaderboard_kind = "artists"


class SongLeaderboard(LeaderboardList):
    serializer_class = SongLeaderboardSerializer
    leaderboard_kind = "songs"
