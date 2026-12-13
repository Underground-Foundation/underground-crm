import datetime
import random
import zoneinfo

import django.test
from django import forms
from django.utils import timezone

from underground_crm.forms.event_time import (
    WallClockDateTimeField,
    place_in_time_zone,
)
from underground_crm.test.verified_comments import VerifiedCommentMixin

# Time zones whose clocks disagree with each other for much of the year, any of which an editor
# or an event could be in.
AUSTRALIAN_TIME_ZONES = (
    "Australia/Perth",
    "Australia/Darwin",
    "Australia/Adelaide",
    "Australia/Brisbane",
    "Australia/Melbourne",
    "Australia/Hobart",
)
MELBOURNE = zoneinfo.ZoneInfo("Australia/Melbourne")

# Victoria's clocks go forward from 2 a.m. to 3 a.m. on the first Sunday of October, and back
# from 3 a.m. to 2 a.m. on the first Sunday of April.
SKIPPED_IN_MELBOURNE = datetime.datetime(2026, 10, 4, 2, 30)
REPEATED_IN_MELBOURNE = datetime.datetime(2027, 4, 4, 2, 30)


class WallClockDateTimeFieldTest(VerifiedCommentMixin, django.test.SimpleTestCase):
    def test_typed_time_keeps_no_time_zone(self):
        self.assert_docstring_claim_has_checkmark(
            documented=WallClockDateTimeField, name="WallClockDateTimeField", stems=("typed",)
        )
        typed = datetime.datetime(2026, 12, 31, 12, random.choice((0, 15, 30, 45)))
        editors_time_zone = random.choice(AUSTRALIAN_TIME_ZONES)

        with timezone.override(zoneinfo.ZoneInfo(editors_time_zone)):
            cleaned = WallClockDateTimeField().clean(typed.strftime("%Y-%m-%d %H:%M"))

        self.assertEqual(
            cleaned,
            typed,
            msg=f"An editor in {editors_time_zone} must not change the time that they typed",
        )

    def test_typed_time_that_the_current_time_zone_skips_is_still_accepted(self):
        """The event may be somewhere whose clocks don't change on that night."""
        with timezone.override(MELBOURNE):
            cleaned = WallClockDateTimeField().clean(
                SKIPPED_IN_MELBOURNE.strftime("%Y-%m-%d %H:%M")
            )
        self.assertEqual(cleaned, SKIPPED_IN_MELBOURNE)


class PlaceInTimeZoneTest(VerifiedCommentMixin, django.test.SimpleTestCase):
    def test_ordinary_time_is_placed_in_the_time_zone(self):
        time_zone = zoneinfo.ZoneInfo(random.choice(AUSTRALIAN_TIME_ZONES))
        wall_clock = datetime.datetime(2026, 12, 31, 12, 0)

        placed = place_in_time_zone(wall_clock=wall_clock, time_zone=time_zone)

        self.assertEqual(placed, wall_clock.replace(tzinfo=time_zone))

    def test_skipped_and_repeated_times_are_rejected(self):
        self.assert_docstring_claim_has_checkmark(
            documented=place_in_time_zone, name="place_in_time_zone", stems=("skip", "twice")
        )
        for wall_clock in (SKIPPED_IN_MELBOURNE, REPEATED_IN_MELBOURNE):
            with self.subTest(wall_clock=wall_clock):
                with self.assertRaises(forms.ValidationError):
                    place_in_time_zone(wall_clock=wall_clock, time_zone=MELBOURNE)

    def test_time_skipped_elsewhere_is_accepted_where_clocks_do_not_change(self):
        brisbane = zoneinfo.ZoneInfo("Australia/Brisbane")
        placed = place_in_time_zone(wall_clock=SKIPPED_IN_MELBOURNE, time_zone=brisbane)
        self.assertEqual(
            placed,
            SKIPPED_IN_MELBOURNE.replace(tzinfo=brisbane),
            msg="Queensland has no daylight saving, so its clocks show every time of the night",
        )
