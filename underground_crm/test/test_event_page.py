import logging
import random
from datetime import (
    datetime,
    timedelta,
)
from zoneinfo import ZoneInfo

import django.test
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from django.utils import (
    formats,
    timezone,
)
from wagtail.models import (
    Page,
    Site,
)
from wagtail.test.utils.form_data import (
    nested_form_data,
    streamfield,
)
from wagtail.users.models import UserProfile

from underground_crm.formats.en_AU import formats as en_au_formats
from underground_crm.forms.event_guest import EventGuestForm
from underground_crm.models import pages
from underground_crm.models.address import Address
from underground_crm.models.pages import (
    EventGuest,
    EventPage,
    EventPageForm,
    FeedPage,
)
from underground_crm.test.form_inputs import checkbox_input
from underground_crm.test.verified_comments import VerifiedCommentMixin

logger = logging.getLogger(__name__)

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
MELBOURNE = ZoneInfo("Australia/Melbourne")
BRISBANE = ZoneInfo("Australia/Brisbane")

# Victoria's clocks go forward from 2 a.m. to 3 a.m. on the first Sunday of October, and back
# from 3 a.m. to 2 a.m. on the first Sunday of April.
SKIPPED_IN_MELBOURNE = datetime(2026, 10, 4, 2, 30)
REPEATED_IN_MELBOURNE = datetime(2027, 4, 4, 2, 30)

Person = get_user_model()


class EventGuestFormTest(django.test.TestCase):
    """
    EventPage extends FormPage, but its form always asks a baseline
    "how many guests are you bringing" question (a real EventGuest field,
    not a generic input block answer) on top of any admin-added inputs — and
    submitting it creates an EventGuest (a FormSubmission subclass), not a
    plain FormSubmission.
    """

    def setUp(self):
        self.factory = RequestFactory()

        root = Page.objects.get(id=1)
        event_start = datetime(2026, 8, 15, 18, 0, tzinfo=ZoneInfo("Australia/Melbourne"))
        self.event_page = EventPage(
            title="Fundraising dinner",
            slug="fundraising-dinner",
            start_time=event_start,
            end_time=event_start + timedelta(hours=3),
            # A checkbox staff added via the CMS
            body=[("checkbox", checkbox_input("I need a parking spot"))],
        )
        root.add_child(instance=self.event_page)
        self.event_page.refresh_from_db()
        (self.parking_spot,) = self.event_page.inputs

    def _field_name(self, input_block) -> str:
        return f"input_{input_block.id}"

    def test_baseline_extra_guests_field_is_always_present(self):
        request = self.factory.post("/fundraising-dinner/", {})
        request.user = AnonymousUser()
        form = EventGuestForm(request=request, page=self.event_page)
        self.assertIn(
            "extra_guests",
            form.fields,
            msg="extra_guests must be on every event's form, not something staff opt into",
        )

    def test_authenticated_rsvp_creates_event_guest_with_extra_guests(self):
        member = Person.objects.create_user(email="attendee@example.com", password="password")
        request = self.factory.post(
            "/fundraising-dinner/",
            {"extra_guests": "2", self._field_name(self.parking_spot): "on"},
        )
        request.user = member

        form = EventGuestForm(request.POST, request=request, page=self.event_page)
        self.assertTrue(form.is_valid(), msg=f"Form errors: {form.errors}")
        submission = form.save()

        self.assertIsInstance(submission, EventGuest)
        self.assertTrue(submission.is_authenticated)
        self.assertEqual(submission.person_id, member.pk)
        self.assertEqual(submission.extra_guests, 2)

        # Admin-added inputs still work as ordinary SubmittedField rows against
        # the same EventGuest (which is itself a FormSubmission).
        submitted_field = submission.submitted_fields.get(block_id=str(self.parking_spot.id))
        self.assertTrue(submitted_field.has_value)

    def test_anonymous_rsvp_creates_placeholder_person_but_leaves_fk_unset(self):
        starting_person_count = Person.objects.count()
        request = self.factory.post(
            "/fundraising-dinner/",
            {
                "extra_guests": "1",
                "email": "guest@example.com",
                "first_name": "Gia",
                "last_name": "Guest",
            },
        )
        request.user = AnonymousUser()

        form = EventGuestForm(request.POST, request=request, page=self.event_page)
        self.assertTrue(form.is_valid(), msg=f"Form errors: {form.errors}")
        submission = form.save()

        self.assertFalse(submission.is_authenticated)
        self.assertIsNone(submission.person)
        self.assertEqual(submission.email_address, "guest@example.com")
        self.assertEqual(submission.extra_guests, 1)
        self.assertEqual(Person.objects.count(), starting_person_count + 1)

    def test_extra_guests_defaults_to_zero_when_left_blank(self):
        member = Person.objects.create_user(email="lightweight@example.com", password="password")
        request = self.factory.post("/fundraising-dinner/", {})
        request.user = member

        form = EventGuestForm(request.POST, request=request, page=self.event_page)
        self.assertTrue(form.is_valid(), msg=f"Form errors: {form.errors}")
        submission = form.save()
        self.assertEqual(submission.extra_guests, 0)


class RecordRsvpEngagementTest(django.test.TestCase):
    def setUp(self):
        root = Page.objects.get(id=1)
        event_start = datetime(2026, 9, 1, 10, 0, tzinfo=ZoneInfo("Australia/Melbourne"))
        self.event_page = EventPage(
            title="Members meetup",
            slug="members-meetup",
            start_time=event_start,
            end_time=event_start + timedelta(hours=2),
        )
        root.add_child(instance=self.event_page)

    def test_authenticated_rsvp_records_engagement_for_that_person(self):
        from underground_crm.models import Engagement
        from underground_crm.tasks import record_rsvp_engagement

        member = Person.objects.create_user(email="attendee2@example.com", password="password")
        event_guest = EventGuest.objects.create(
            is_authenticated=True, person=member, page=self.event_page
        )

        record_rsvp_engagement(str(event_guest.pk))

        engagement = Engagement.objects.get(person=member, action_type=Engagement.RSVP)
        self.assertEqual(engagement.page_title, self.event_page.title)

    def test_anonymous_rsvp_still_records_engagement_for_the_resolved_person(self):
        """
        The signal tags an engagement even for an unauthenticated RSVP — it
        resolves the same placeholder/matched Person that
        FormSubmissionForm.save() already created or confirmed by email.
        """
        from underground_crm.models import Engagement

        placeholder = Person.objects.create(
            email="anon-attendee@example.com", first_name="Anon", is_active=True
        )
        event_guest = EventGuest.objects.create(
            is_authenticated=False,
            email_address=placeholder.email,
            page=self.event_page,
        )

        from underground_crm.tasks import record_rsvp_engagement

        record_rsvp_engagement(str(event_guest.pk))

        engagement = Engagement.objects.get(person=placeholder, action_type=Engagement.RSVP)
        self.assertEqual(engagement.page_title, self.event_page.title)


class EventPageFormTest(VerifiedCommentMixin, django.test.TestCase):
    """
    The admin form of an EventPage offers its start time, end time and venue,
    and collects the venue as a structured address (see EventPageForm) rather
    than as a choice among every Address record.
    """

    def setUp(self):
        self.editor = Person.objects.create_superuser(email="editor@example.com", password="pw")
        self.venue = Address.objects.create(
            line1="1 Example Street", city="Melbourne", state="VIC", postcode="3000"
        )
        self.event_page = EventPage(
            title="Lunch",
            slug="lunch",
            start_time=datetime(2026, 12, 31, 12, 0, tzinfo=ZoneInfo("Australia/Melbourne")),
            venue=self.venue,
        )
        Page.objects.get(id=1).add_child(instance=self.event_page)
        self.form_class = EventPage.edit_handler.bind_to_model(EventPage).get_form_class()

    def _form(
        self,
        *,
        start_time: str = "2026-12-31 12:00",
        time_zone: str = settings.TIME_ZONE,
        **venue_components: str,
    ):
        # A MultiWidget names its inputs <name>_<index>; see ADDRESS_COMPONENTS
        # for the order, which ends with the hidden G-NAF ID.
        components = {f"venue_address_{index}": "" for index in range(7)}
        components.update(
            {f"venue_address_{index}": value for index, value in venue_components.items()}
        )
        data = nested_form_data(
            {
                "title": "Lunch",
                "slug": "lunch",
                "start_time": start_time,
                "end_time": "",
                "time_zone": time_zone,
                "intro": streamfield([]),
                "body": streamfield([]),
            }
        )
        data.update(components)
        return self.form_class(
            data,
            instance=self.event_page,
            for_user=self.editor,
            parent_page=self.event_page.get_parent(),
        )

    def test_time_and_venue_are_offered(self):
        self.assert_docstring_claim_has_checkmark(
            documented=EventPageForm, name="EventPageForm", stems=("choice", "Address record")
        )
        form = self.form_class(instance=self.event_page, for_user=self.editor)
        for name in ("start_time", "end_time", "time_zone", "venue_address"):
            self.assertIn(name, form.fields, msg=f"{name} must be editable in the admin")
        self.assertNotIn(
            "venue",
            form.fields,
            msg="The venue must not be chosen from a list of every Address record",
        )

    def test_unchanged_venue_keeps_its_record(self):
        form = self._form(**{"0": "1 Example Street", "3": "Melbourne", "4": "VIC", "5": "3000"})
        self.assertTrue(form.is_valid(), msg=f"Form errors: {form.errors}")
        page = form.save()
        self.assertEqual(page.venue_id, self.venue.pk)
        self.assertEqual(Address.objects.count(), 1)

    def test_changed_venue_saves_a_new_record_and_leaves_the_old_one(self):
        self.assert_docstring_claim_has_checkmark(
            documented=EventPageForm, name="EventPageForm", stems=("never alters",)
        )
        form = self._form(**{"0": "2 Other Road", "3": "Carlton", "4": "VIC", "5": "3053"})
        self.assertTrue(form.is_valid(), msg=f"Form errors: {form.errors}")
        page = form.save()
        self.assertNotEqual(page.venue_id, self.venue.pk)
        self.assertEqual(page.venue.line1, "2 Other Road")
        self.venue.refresh_from_db()
        self.assertEqual(self.venue.line1, "1 Example Street")

    def test_blank_venue_clears_it(self):
        form = self._form()
        self.assertTrue(form.is_valid(), msg=f"Form errors: {form.errors}")
        self.assertIsNone(form.save().venue)

    def _choose_time_zones_of_editor_and_event(self) -> tuple[ZoneInfo, ZoneInfo]:
        editors_time_zone, events_time_zone = random.sample(AUSTRALIAN_TIME_ZONES, k=2)
        return ZoneInfo(editors_time_zone), ZoneInfo(events_time_zone)

    def test_typed_times_are_read_in_the_events_time_zone(self):
        self.assert_docstring_claim_has_checkmark(
            documented=EventPageForm.full_clean,
            name="EventPageForm.full_clean",
            stems=("typed", "event's own time zone"),
        )
        editors_time_zone, events_time_zone = self._choose_time_zones_of_editor_and_event()
        typed = datetime(2026, 12, 31, 12, 0)

        # The Wagtail admin makes the editor's own time zone the current one.
        with timezone.override(editors_time_zone):
            form = self._form(
                start_time=typed.strftime("%Y-%m-%d %H:%M"), time_zone=events_time_zone.key
            )
            self.assertTrue(form.is_valid(), msg=f"Form errors: {form.errors}")
            page = form.save()

        page.refresh_from_db()
        self.assertEqual(page.time_zone, events_time_zone)
        self.assertEqual(
            page.start_time,
            typed.replace(tzinfo=events_time_zone),
            msg=f"An editor in {editors_time_zone.key} typed the time at a venue in "
            f"{events_time_zone.key}",
        )

    def test_stored_times_are_shown_as_the_clocks_at_the_venue_show_them(self):
        self.assert_claim_has_checkmark(
            module=pages,
            declaration="for name in self.EVENT_TIME_FIELDS:",
            stems=("shown", "event's own time zone"),
        )
        editors_time_zone, events_time_zone = self._choose_time_zones_of_editor_and_event()
        at_the_venue = datetime(2026, 12, 31, 12, 0)
        self.event_page.time_zone = events_time_zone
        self.event_page.start_time = at_the_venue.replace(tzinfo=events_time_zone)

        with timezone.override(editors_time_zone):
            form = self.form_class(instance=self.event_page, for_user=self.editor)
            shown = form["start_time"].value()

        self.assertEqual(shown, at_the_venue)

    def test_times_that_the_events_clocks_skip_or_repeat_are_rejected(self):
        for naive_time in (SKIPPED_IN_MELBOURNE, REPEATED_IN_MELBOURNE):
            with self.subTest(naive_time=naive_time):
                form = self._form(
                    start_time=naive_time.strftime("%Y-%m-%d %H:%M"), time_zone=MELBOURNE.key
                )
                self.assertFalse(form.is_valid())
                self.assertTrue(
                    form.has_error("start_time", code="ambiguous_timezone"),
                    msg=f"Form errors: {form.errors}",
                )
                self.assertIn(
                    MELBOURNE.key,
                    form.errors["start_time"][0],
                    msg="The error names the event's time zone, not the editor's",
                )

    def test_time_skipped_in_the_editors_time_zone_is_accepted_where_clocks_do_not_change(
        self,
    ):
        with timezone.override(MELBOURNE):
            form = self._form(
                start_time=SKIPPED_IN_MELBOURNE.strftime("%Y-%m-%d %H:%M"), time_zone=BRISBANE.key
            )
            self.assertTrue(form.is_valid(), msg=f"Form errors: {form.errors}")
            page = form.save()
        self.assertEqual(
            page.start_time,
            SKIPPED_IN_MELBOURNE.replace(tzinfo=BRISBANE),
            msg="Queensland has no daylight saving, so its clocks show every time of the night",
        )

    def _add_form_for_editor_in(self, editors_time_zone: str):
        """The form that Wagtail shows for adding an event, to an editor who chose
        editors_time_zone in their account settings ("" for none)."""
        profile = UserProfile.get_for_user(self.editor)
        profile.current_time_zone = editors_time_zone
        profile.save()
        new_event = EventPage(title="Branch meeting")
        return self.form_class(
            instance=new_event, for_user=self.editor, parent_page=self.event_page.get_parent()
        )

    def test_new_event_is_offered_the_editors_own_time_zone(self):
        self.assert_claim_has_checkmark(
            module=pages,
            declaration='self.initial["time_zone"] = get_editors_time_zone(self.for_user)',
            stems=("editor", "TIME_ZONE"),
        )
        editors_time_zone = random.choice(
            [name for name in AUSTRALIAN_TIME_ZONES if name != settings.TIME_ZONE]
        )
        form = self._add_form_for_editor_in(editors_time_zone)
        self.assertEqual(
            form["time_zone"].value(),
            editors_time_zone,
            msg="An editor's account settings, not the site's TIME_ZONE, give a new event's "
            "time zone",
        )

    def test_new_event_falls_back_to_the_sites_time_zone_for_an_editor_without_one(self):
        form = self._add_form_for_editor_in("")
        self.assertEqual(
            form["time_zone"].value(),
            settings.TIME_ZONE,
            msg="Wagtail reads an editor who has chosen no time zone as being in TIME_ZONE",
        )

    def test_existing_event_keeps_its_own_time_zone(self):
        editors_time_zone, events_time_zone = self._choose_time_zones_of_editor_and_event()
        self.event_page.time_zone = events_time_zone
        profile = UserProfile.get_for_user(self.editor)
        profile.current_time_zone = editors_time_zone.key
        profile.save()

        form = self.form_class(instance=self.event_page, for_user=self.editor)

        self.assertEqual(
            form["time_zone"].value(),
            events_time_zone,
            msg="Opening an event must not move it into the time zone of whoever edits it",
        )

    def test_unknown_time_zone_is_rejected(self):
        form = self._form(time_zone="Australia/Fitzroy")
        self.assertFalse(form.is_valid())
        self.assertIn("time_zone", form.errors)

    def test_unknown_time_zone_leaves_the_times_without_errors_of_their_own(self):
        self.assert_claim_has_checkmark(
            module=pages,
            declaration="with timezone.override(self._get_submitted_time_zone() or datetime.UTC):",
            stems=("UTC", "skipped"),
        )
        with timezone.override(MELBOURNE):
            form = self._form(
                start_time=SKIPPED_IN_MELBOURNE.strftime("%Y-%m-%d %H:%M"),
                time_zone="Australia/Fitzroy",
            )
            self.assertFalse(form.is_valid())
        self.assertNotIn(
            "start_time",
            form.errors,
            msg="A time can only be skipped in a known time zone, and the editor's own "
            "time zone is not the event's",
        )


class EventPageRenderingTest(VerifiedCommentMixin, django.test.TestCase):
    def setUp(self):
        self.events = FeedPage(title="Events", slug="events")
        Site.objects.get(is_default_site=True).root_page.add_child(instance=self.events)

    def test_times_are_shown_in_the_events_time_zone_with_its_abbreviation(self):
        events_time_zone = ZoneInfo(random.choice(AUSTRALIAN_TIME_ZONES))
        start = datetime(2026, 12, 31, 12, 0, tzinfo=events_time_zone)
        event_page = EventPage(
            title="New Year's Eve lunch",
            slug="new-years-eve-lunch",
            start_time=start,
            end_time=start + timedelta(hours=3),
            time_zone=events_time_zone,
        )
        self.events.add_child(instance=event_page)

        response = self.client.get(event_page.url)

        self.assertContains(
            response,
            start.strftime("%Z"),
        )
        self.assertContains(
            response,
            f'<small class="event-time-zone text-muted">({events_time_zone.key})</small>',
            html=True,
            msg_prefix="The time zone is named in full, which says whether daylight saving "
            "applies there",
        )
        self.assertContains(
            response,
            "12:00pm",
            msg_prefix="The event starts at noon by the clocks at the venue",
        )

    def test_underscores_of_a_time_zone_are_written_as_spaces(self):
        lord_howe = ZoneInfo("Australia/Lord_Howe")
        start = datetime(2026, 11, 14, 9, 0, tzinfo=lord_howe)
        event_page = self._add_event(start=start, end=start + timedelta(hours=random.randint(1, 8)))

        response = self.client.get(event_page.url)

        self.assertContains(response, lord_howe.key.replace("_", " "))
        self.assertNotContains(response, lord_howe.key)

    def test_noon_is_written_as_a_time(self):
        self.assert_claim_has_checkmark(
            module=en_au_formats, declaration="TWELVE_HOUR_TIME =", stems=("noon", "12:00pm")
        )
        start = datetime(2026, 11, 14, 12, 0, tzinfo=ZoneInfo(random.choice(AUSTRALIAN_TIME_ZONES)))
        event_page = self._add_event(start=start, end=start + timedelta(hours=random.randint(1, 8)))

        response = self.client.get(event_page.url)

        self.assertContains(response, "12:00pm")
        self.assertNotContains(response, "noon")
        self.assertNotContains(response, "p.m.")

    def _add_event(
        self, *, start: datetime, end: datetime, capacity: int | None = None
    ) -> EventPage:
        event_page = EventPage(
            title="State conference",
            slug="state-conference",
            start_time=start,
            end_time=end,
            time_zone=start.tzinfo,
            capacity=capacity,
        )
        self.events.add_child(instance=event_page)
        return event_page

    def test_time_zone_of_an_event_is_named_once(self):
        start = datetime(2026, 11, 14, 9, 0, tzinfo=ZoneInfo(random.choice(AUSTRALIAN_TIME_ZONES)))
        end = start + timedelta(days=random.randint(0, 3), hours=8)
        event_page = self._add_event(start=start, end=end)

        response = self.client.get(event_page.url)

        self.assertContains(
            response,
            start.strftime("%Z"),
            count=1,
            msg_prefix="The start and end share an abbreviation, which follows the end alone",
        )

    def test_time_zone_is_named_at_both_ends_when_the_clocks_change_during_the_event(self):
        # The event runs from the day before Melbourne's clocks go back to the day after.
        start = (REPEATED_IN_MELBOURNE - timedelta(days=1)).replace(tzinfo=MELBOURNE)
        end = (REPEATED_IN_MELBOURNE + timedelta(days=1)).replace(tzinfo=MELBOURNE)
        self.assertNotEqual(start.strftime("%Z"), end.strftime("%Z"))
        event_page = self._add_event(start=start, end=end)

        response = self.client.get(event_page.url)

        self.assertContains(response, start.strftime("%Z"))
        self.assertContains(response, end.strftime("%Z"))

    def test_end_of_an_event_on_one_day_is_shown_without_its_date(self):
        start = datetime(2026, 11, 14, 9, 0, tzinfo=ZoneInfo(random.choice(AUSTRALIAN_TIME_ZONES)))
        end = start + timedelta(hours=random.randint(1, 8))
        event_page = self._add_event(start=start, end=end)
        self.assertFalse(event_page.is_multi_day)

        response = self.client.get(event_page.url)

        self.assertContains(response, formats.date_format(end, "TIME_FORMAT"))
        self.assertNotContains(
            response,
            formats.date_format(end, "DATETIME_FORMAT"),
            msg_prefix="The end's date would only repeat the start's",
        )

    def test_end_of_an_event_over_several_days_is_shown_with_its_date(self):
        start = datetime(2026, 11, 14, 9, 0, tzinfo=ZoneInfo(random.choice(AUSTRALIAN_TIME_ZONES)))
        end = start + timedelta(days=random.randint(1, 3), hours=8)
        event_page = self._add_event(start=start, end=end)
        self.assertTrue(event_page.is_multi_day)

        response = self.client.get(event_page.url)

        self.assertContains(response, formats.date_format(end, "DATETIME_FORMAT"))

    def test_capacity_is_shown(self):
        start = datetime(2026, 11, 14, 9, 0, tzinfo=ZoneInfo(random.choice(AUSTRALIAN_TIME_ZONES)))
        capacity = random.randint(20, 500)
        event_page = self._add_event(start=start, end=start + timedelta(hours=8), capacity=capacity)

        response = self.client.get(event_page.url)

        self.assertContains(
            response, f'<p class="event-capacity">Capacity: {capacity}</p>', html=True
        )

    def test_login_notice_follows_the_invitation_to_rsvp(self):
        start = datetime(2026, 11, 14, 9, 0, tzinfo=ZoneInfo(random.choice(AUSTRALIAN_TIME_ZONES)))
        event_page = self._add_event(start=start, end=start + timedelta(hours=8))
        invitation = "Will you be joining us?"
        login_notice = "You are not logged in."

        response = self.client.get(event_page.url)

        self.assertContains(
            response,
            login_notice,
            count=1,
            msg_prefix="The notice is moved from the top of the form, not repeated",
        )
        html = response.content.decode()
        self.assertLess(html.index(invitation), html.index(login_notice))


class EventPageStartTest(django.test.TestCase):
    """has_started compares the start time with the current moment, wherever the event is."""

    def _event_starting(self, *, after: timedelta) -> EventPage:
        events_time_zone = ZoneInfo(random.choice(AUSTRALIAN_TIME_ZONES))
        return EventPage(
            title="Branch meeting",
            start_time=timezone.localtime(timezone.now() + after, events_time_zone),
            time_zone=events_time_zone,
        )

    def test_event_that_started_an_hour_ago_has_started(self):
        self.assertTrue(self._event_starting(after=-timedelta(hours=1)).has_started)

    def test_event_starting_in_an_hour_has_not_started(self):
        self.assertFalse(self._event_starting(after=timedelta(hours=1)).has_started)

    def test_event_without_a_start_time_cannot_say(self):
        self.assertIsNone(EventPage(title="Branch meeting").has_started)
