"""Translate one review into the same evidence operation used by collection."""

from urllib.parse import urlsplit

from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction

from main.cache_invalidation import flush_refresh
from main.models import Artist, EpisodeStatus

from . import Claim
from .providers import OFFICIAL_HOSTS, REPORT_HOSTS
from .reconcile import reconcile


class ReviewForm(forms.Form):
    version = forms.IntegerField(widget=forms.HiddenInput)
    action = forms.ChoiceField(
        choices=[
            ("attach", "Attach evidence, withdraw a claim or link an alias"),
            ("confirm", "Confirm verified winner"),
            ("no_award", "Confirm sourced episode status"),
            ("insufficient", "Keep open for more evidence"),
            ("correction", "Escalate a catalogue correction"),
            ("reopen", "Reopen a mistaken resolution"),
        ]
    )
    reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), max_length=2000)
    url = forms.URLField(
        label="Public source URL",
        required=False,
        max_length=1000,
        assume_scheme="https",
    )
    origin = forms.CharField(
        required=False,
        max_length=150,
        help_text="For reports, identify the original newsroom. Use the same "
        "origin for syndications of the same report.",
    )
    outcome = forms.ChoiceField(
        required=False,
        choices=[
            ("", "No new source"),
            ("winner", "Winner"),
            *EpisodeStatus.Status.choices,
        ],
    )
    artist = forms.CharField(required=False, max_length=200)
    song = forms.CharField(required=False, max_length=300)
    online_only = forms.BooleanField(required=False)
    rescheduled_to = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    withdraw = forms.ChoiceField(
        required=False,
        label="Withdraw disproved claim",
        help_text="Choose Attach and explain the withdrawal in your reason.",
    )
    alias = forms.ChoiceField(required=False, label="Source credit to link")
    canonical = forms.ModelChoiceField(
        required=False,
        queryset=Artist.objects.all(),
        label="Catalogue artist",
    )

    def __init__(self, gap, *args):
        super().__init__(*args, initial={"version": gap.version})
        self.gap = gap
        self.claims = {
            str(e.pk): e
            for e in gap.evidence.filter(current=True)
            .exclude(outcome="withdrawn")
            # An attestation has no source to disprove; reopen the date instead.
            .exclude(kind="reviewer")
        }
        self.fields["withdraw"].choices = [("", "None")] + [
            (pk, f"#{pk} {e.publisher} · {e.outcome} {e.artist} {e.song}")
            for pk, e in self.claims.items()
        ]
        names = {e.artist for e in self.claims.values() if e.outcome == "winner"}
        self.fields["alias"].choices = [("", "None")] + [(n, n) for n in sorted(names)]
        hosts = OFFICIAL_HOSTS.get(gap.show.slug, set()).union(*REPORT_HOSTS.values())
        self.fields["url"].help_text = (
            "Approved sources include "
            + ", ".join(sorted(hosts))
            + ". Reddit /r/kpop/ links are leads only."
        )

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if bool(data["alias"]) != bool(data["canonical"]):
            raise ValidationError("Select both a source credit and a catalogue artist.")
        if data["withdraw"] and (data["action"] != "attach" or data["url"]):
            raise ValidationError("Withdraw one claim separately using Attach.")
        if data["action"] == "attach" and not (
            data["url"] or data["withdraw"] or data["alias"]
        ):
            raise ValidationError("Choose a claim, source or alias to review.")
        if bool(data["url"]) != bool(data["outcome"]):
            raise ValidationError("Give both a source URL and its outcome.")
        if data["outcome"] == "winner":
            if not data["artist"] or not data["song"]:
                raise ValidationError("A winner needs both artist and song.")
        elif data["artist"] or data["song"] or data["online_only"]:
            raise ValidationError("Only fill in award details for a winning source.")
        if data["url"]:
            url = urlsplit(data["url"])
            host = url.hostname
            publisher = next(
                (p for p, hosts in REPORT_HOSTS.items() if host in hosts), None
            )
            if publisher:
                kind = "report"
                if not data["origin"]:
                    raise ValidationError("Identify the original reporting source.")
            elif host in OFFICIAL_HOSTS.get(self.gap.show.slug, set()):
                kind, publisher = "official", host
            elif host in {"www.reddit.com", "reddit.com", "old.reddit.com"} and (
                url.path.startswith("/r/kpop/") and len(url.path) > len("/r/kpop/")
            ):
                kind, publisher = "reddit", "Reddit"
            else:
                raise ValidationError("Use an approved source for this show.")
            data["claim"] = Claim(
                publisher=publisher,
                kind=kind,
                **{
                    k: data[k]
                    for k in (
                        "url",
                        "origin",
                        "artist",
                        "song",
                        "outcome",
                        "online_only",
                    )
                },
            )
        elif data["withdraw"]:
            e = self.claims[data["withdraw"]]
            data["claim"] = Claim(
                publisher=e.publisher,
                kind=e.kind,
                url=e.url,
                outcome="withdrawn",
            )
        return data

    @transaction.atomic
    def apply(self, actor):
        data = self.cleaned_data
        gap = reconcile(
            self.gap.show,
            self.gap.date,
            [data["claim"]] if "claim" in data else [],
            actor=actor,
            version=data["version"],
            action=data["action"],
            reason=data["reason"],
            rescheduled_to=data["rescheduled_to"],
            alias=(data["alias"], data["canonical"]) if data["alias"] else None,
        )
        transaction.on_commit(flush_refresh, robust=True)
        return gap
