"""
The date and time of an event, as the clocks at its venue show them.

A Django DateTimeField reads the date and time that somebody types as belonging to the
current time zone, which in the Wagtail admin is the editor's own (from their account
settings, falling back to TIME_ZONE). For an event, that is the wrong time zone whenever the
editor is somewhere other than the venue. The fields here leave the date and time without a
time zone, so that the form can place them in the time zone chosen for the event.
"""

import datetime
import zoneinfo

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


def get_time_zone_choices() -> list[tuple[str, str]]:
    return [(name, name) for name in sorted(zoneinfo.available_timezones())]


class WallClockDateTimeField(forms.DateTimeField):
    """
    A DateTimeField whose value has no time zone: the date and time exactly as they were typed
    (✅), whatever time zone is current.
    """

    def to_python(self, value) -> datetime.datetime | None:
        # The parent class attaches the current time zone to what it parses. UTC has no
        # daylight saving, so no typed time is missing from it or repeated in it, and taking
        # UTC away again gives back exactly what was typed.
        with timezone.override(datetime.UTC):
            parsed = super().to_python(value)
        if parsed is None:
            return None
        return timezone.make_naive(parsed, datetime.UTC)

    @classmethod
    def replace(cls, generated: forms.DateTimeField) -> "WallClockDateTimeField":
        """Make a field with the label, help text, widget and requirement of a generated one."""
        return cls(
            required=generated.required,
            label=generated.label,
            help_text=generated.help_text,
            widget=generated.widget,
        )


def place_in_time_zone(
    *, wall_clock: datetime.datetime, time_zone: zoneinfo.ZoneInfo
) -> datetime.datetime:
    """
    Attach a time zone to a date and time that are read from its clocks. Raises a
    ValidationError for a time that those clocks skip, or show twice, when daylight saving
    starts or ends (✅), since nobody could tell which moment was meant.
    """
    earlier = wall_clock.replace(tzinfo=time_zone, fold=0)
    later = wall_clock.replace(tzinfo=time_zone, fold=1)
    if earlier.utcoffset() != later.utcoffset():
        raise forms.ValidationError(
            _(
                "The clocks in %(time_zone)s change around %(time)s, so that time is either "
                "skipped or shown twice. Please choose another time."
            ),
            code="ambiguous_or_imaginary",
            params={"time_zone": time_zone.key, "time": wall_clock.strftime("%H:%M")},
        )
    return earlier
