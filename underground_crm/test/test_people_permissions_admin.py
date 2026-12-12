"""
These tests cover how the Django admin honors permissions over people granted through saved
PeopleFilters: what each kind of grant is shown and may change, the side doors that stay
closed to it, the lock on filters that decide permissions, and that staff holding Django's
ordinary person permissions see what they always saw.

As in test_people_permissions.py, the "Brunswick volunteers" group is granted permissions on
a filter matching the people whose home is in Brunswick, and Fitzroy is outside the grant.
"""

import datetime
import json
from decimal import Decimal

import django.test
from bs4 import BeautifulSoup
from django.contrib import admin
from django.contrib.admin.utils import flatten_fieldsets
from django.contrib.auth import get_user_model
from django.contrib.auth.models import (
    Group,
    Permission,
)
from django.forms import (
    CheckboxInput,
    MultiWidget,
)
from django.test import RequestFactory
from django.urls import reverse
from django.utils import (
    timezone,
    translation,
)
from guardian.shortcuts import assign_perm

from underground_crm import admin as underground_admin
from underground_crm import people_permissions
from underground_crm.models import (
    Address,
    Interaction,
    Membership,
    MembershipType,
    PeopleFilter,
    PersonNote,
    Tag,
)
from underground_crm.models import person as person_module
from underground_crm.scoped_person_permission import ScopedPersonPermission
from underground_crm.test.verified_comments import VerifiedCommentMixin

Person = get_user_model()

PASSWORD = "correct-horse-battery"
BRUNSWICK = "Brunswick"
FITZROY = "Fitzroy"
BRUNSWICK_STREET = "19 Carnarvon St"
FITZROY_STREET = "120 Gertrude St"
RESIDENT_EMAIL = "liam.obrien@example.com"
RESIDENT_FIRST_NAME = "Liam"
FITZROY_FIRST_NAME = "Mei"
CHANGED_FIRST_NAME = "William"
ATTACKER_EMAIL = "aroha.takeover@example.com"
NEW_NOTE = "Prefers to be called after 6pm, and has offered to host a street stall."
EXISTING_NOTE = "Asked us to keep their recent hospital stay confidential."
INTERACTION_NOTE = "Keen to doorknock on Sydney Road before the council election."


def _qualify_codename(permission: ScopedPersonPermission) -> str:
    return f"{people_permissions.APP_LABEL}.{permission}"


def _get_change_url(person: Person) -> str:
    return reverse("admin:underground_crm_person_change", args=[person.pk])


def extract_change_form_data(response) -> dict[str, object]:
    """
    Extract the data that a browser would submit, unchanged, from the admin change form in this
    response: the main form's editable fields and every inline formset's management form
    and rows. A test then alters only what the user is supposed to have typed.
    """
    data: dict[str, object] = {}

    def add_form_data(form) -> None:
        for name, field in form.fields.items():
            key = form.add_prefix(name)
            value = form[name].value()
            if isinstance(field.widget, CheckboxInput):
                if value:
                    data[key] = "on"
            elif isinstance(field.widget, MultiWidget):
                for index, part in enumerate(field.widget.decompress(value)):
                    data[f"{key}_{index}"] = "" if part is None else str(part)
            elif isinstance(value, (list, tuple)):
                data[key] = [str(item) for item in value]
            else:
                data[key] = "" if value is None else str(value)

    add_form_data(response.context["adminform"].form)
    for inline_admin_formset in response.context["inline_admin_formsets"]:
        formset = inline_admin_formset.formset
        add_form_data(formset.management_form)
        for form in formset.forms:
            add_form_data(form)
    return data


class PeoplePermissionsAdminTestCase(VerifiedCommentMixin, django.test.TestCase):
    def setUp(self) -> None:
        self.volunteers = Group.objects.create(name="Brunswick volunteers")
        # Logging in to the Django admin at all requires staff status.
        self.volunteer = Person.objects.create_user(
            email="aroha.ngata@example.com", password=PASSWORD, is_staff=True
        )
        self.volunteer.groups.add(self.volunteers)
        self.lives_in_brunswick = PeopleFilter.objects.create(
            name="Lives in Brunswick",
            criteria={
                "logic": "AND",
                "rules": [{"field": "home_address__city", "operator": "exact", "value": BRUNSWICK}],
            },
        )
        self.resident = Person.objects.create_user(
            email=RESIDENT_EMAIL,
            first_name=RESIDENT_FIRST_NAME,
            last_name="O'Brien",
            date_of_birth=datetime.date(1988, 4, 23),
            home_address=Address.objects.create(
                line1=BRUNSWICK_STREET, city=BRUNSWICK, state="VIC", postcode="3056"
            ),
        )
        self.fitzroy_resident = Person.objects.create_user(
            email="mei.chen@example.com",
            first_name=FITZROY_FIRST_NAME,
            last_name="Chen",
            home_address=Address.objects.create(
                line1=FITZROY_STREET, city=FITZROY, state="VIC", postcode="3065"
            ),
        )
        self.client.force_login(self.volunteer)

    def _grant(self, *permissions: ScopedPersonPermission) -> None:
        for permission in permissions:
            assign_perm(_qualify_codename(permission), self.volunteers, self.lives_in_brunswick)

    def _create_note_by_fitzroy_resident(self) -> PersonNote:
        return PersonNote.objects.create(
            person=self.resident, created_by=self.fitzroy_resident, text=EXISTING_NOTE
        )

    def _submit_with_one_note(self, person: Person, author: Person, **changes: str):
        data = extract_change_form_data(self.client.get(_get_change_url(person)))
        prefix = PersonNote._meta.get_field("person").remote_field.get_accessor_name()
        data.update(
            {
                f"{prefix}-TOTAL_FORMS": "1",
                f"{prefix}-0-text": NEW_NOTE,
                f"{prefix}-0-created_by": str(author.pk),
            }
        )
        data.update(changes)
        return self.client.post(_get_change_url(person), data)


class MinimalReadingTest(PeoplePermissionsAdminTestCase):
    def setUp(self) -> None:
        super().setUp()
        self._grant(ScopedPersonPermission.MINIMAL_READING)

    def test_the_list_holds_only_the_people_granted(self) -> None:
        response = self.client.get(reverse("admin:underground_crm_person_changelist"))

        self.assertContains(response, RESIDENT_FIRST_NAME)
        self.assertNotContains(response, FITZROY_FIRST_NAME)

    def test_the_list_masks_the_email_address(self) -> None:
        response = self.client.get(reverse("admin:underground_crm_person_changelist"))

        self.assertContains(response, self.resident.partial_email_address)
        self.assertNotContains(response, RESIDENT_EMAIL)

    def test_the_page_shows_the_minimal_fields_alone(self) -> None:
        response = self.client.get(_get_change_url(self.resident))

        self.assertEqual(response.status_code, 200)
        for field in ("first_name", "partial_email", "age", "neighborhood", "do_not_call"):
            self.assertContains(response, f"field-{field}")
        # The email field is checked by the test below, through its value, since its CSS
        # class is a prefix of the minimal email_is_bad field's.
        for field in ("date_of_birth", "support_level", "donations_count", "is_superuser"):
            self.assertNotContains(response, f"field-{field}")

    def test_no_part_of_the_page_reveals_the_email_or_the_street(self) -> None:
        # The title and breadcrumbs print str(person), which must not include the full
        # email address.
        self.assert_claim_has_checkmark(
            module=person_module, declaration="name = self.full_name", stems=("part", "email")
        )
        response = self.client.get(_get_change_url(self.resident))

        self.assertNotContains(response, RESIDENT_EMAIL)
        self.assertNotContains(response, BRUNSWICK_STREET)
        self.assertContains(response, BRUNSWICK, msg_prefix="The neighborhood names the suburb.")

    def test_somebody_outside_the_grant_cannot_be_opened(self) -> None:
        response = self.client.get(_get_change_url(self.fitzroy_resident))

        self.assertRedirects(
            response,
            reverse("admin:index"),
            fetch_redirect_response=False,
            msg_prefix="Django's admin answers a person outside the queryset as missing.",
        )

    def test_the_page_cannot_be_submitted(self) -> None:
        response = self.client.post(
            _get_change_url(self.resident), {"first_name": CHANGED_FIRST_NAME}
        )

        self.assertEqual(response.status_code, 403)

    def test_a_note_cannot_be_added(self) -> None:
        page = self.client.get(_get_change_url(self.resident))
        prefix = PersonNote._meta.get_field("person").remote_field.get_accessor_name()

        # A browser could submit a note even though the form does not offer one.
        response = self.client.post(
            _get_change_url(self.resident),
            {
                f"{prefix}-TOTAL_FORMS": "1",
                f"{prefix}-INITIAL_FORMS": "0",
                f"{prefix}-0-text": NEW_NOTE,
                f"{prefix}-0-created_by": str(self.volunteer.pk),
            },
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(PersonNote.objects.exists(), "Reading should not allow any writing.")
        self.assertFalse(
            any(formset.has_add_permission for formset in page.context["inline_admin_formsets"]),
            "No blank row should be offered to somebody who may only read.",
        )

    def test_the_existing_notes_are_shown_without_email_addresses(self) -> None:
        # This is the comment being verified. If it is deleted deliberately, then this
        # assertion can be deleted too. That a reader cannot add a note is tested above.
        self.assert_claim_has_checkmark(
            module=underground_admin,
            declaration='access_required_to_view = "can_read_notes"',
            stems=("minimal", "note"),
        )
        self._create_note_by_fitzroy_resident()

        response = self.client.get(_get_change_url(self.resident))

        self.assertContains(response, EXISTING_NOTE)
        self.assertContains(response, self.fitzroy_resident.full_name)
        self.assertNotContains(response, RESIDENT_EMAIL)
        self.assertNotContains(
            response,
            self.fitzroy_resident.email,
            msg_prefix="The author of the note lies outside the grant.",
        )

    def test_the_tags_and_memberships_are_shown_without_email_addresses(self) -> None:
        # These are the comments being verified. If they are deleted deliberately, then these
        # assertions can be deleted too.
        self.assert_claim_has_checkmark(
            module=underground_admin, declaration="class PersonTagInline(", stems=("minimal", "tag")
        )
        self.assert_claim_has_checkmark(
            module=underground_admin,
            declaration="class MembershipInline(",
            stems=("minimal", "membership"),
        )
        tag = Tag.objects.create(name="Street stall host")
        self.resident.tags.add(tag)
        membership_type = MembershipType.objects.create(name="Concession membership")
        Membership.objects.create(
            person=self.resident, type=membership_type, started_at=timezone.now()
        )

        response = self.client.get(_get_change_url(self.resident))

        self.assertContains(response, tag.name)
        self.assertContains(response, membership_type.name)
        self.assertNotContains(
            response,
            RESIDENT_EMAIL,
            msg_prefix="Each row's label names the person, which would include their email.",
        )

    def test_the_history_is_withheld(self) -> None:
        response = self.client.get(
            reverse("admin:underground_crm_person_history", args=[self.resident.pk])
        )

        self.assertEqual(
            response.status_code,
            403,
            "The history lists every past value of every field, the withheld ones included.",
        )

    def test_the_person_autocomplete_answers_with_nobody(self) -> None:
        response = self.client.get(
            reverse("admin:autocomplete"),
            {
                "app_label": "underground_crm",
                "model_name": "person",
                "field_name": "recruiter",
                "term": RESIDENT_FIRST_NAME,
            },
        )

        self.assertEqual(
            response.json()["results"],
            [],
            "Somebody reading through filter grants is never shown a widget that searches people.",
        )


class FullReadingTest(PeoplePermissionsAdminTestCase):
    def test_the_page_shows_every_field_but_the_password_and_relationships(self) -> None:
        self._grant(ScopedPersonPermission.FULL_READING)

        response = self.client.get(_get_change_url(self.resident))

        self.assertContains(response, RESIDENT_EMAIL)
        self.assertContains(response, "field-date_of_birth")
        self.assertNotContains(response, "field-password")
        self.assertNotContains(
            response,
            "field-recruiter",
            msg_prefix="The recruiter is another person, who may lie outside the grant.",
        )

    def test_the_page_cannot_be_submitted(self) -> None:
        self._grant(ScopedPersonPermission.FULL_READING)

        response = self.client.post(
            _get_change_url(self.resident), {"first_name": CHANGED_FIRST_NAME}
        )

        self.assertEqual(response.status_code, 403)

    def test_a_note_cannot_be_added(self) -> None:
        self._grant(ScopedPersonPermission.FULL_READING)
        page = self.client.get(_get_change_url(self.resident))
        prefix = PersonNote._meta.get_field("person").remote_field.get_accessor_name()

        # A browser could submit a note even though the form does not offer one.
        response = self.client.post(
            _get_change_url(self.resident),
            {
                f"{prefix}-TOTAL_FORMS": "1",
                f"{prefix}-INITIAL_FORMS": "0",
                f"{prefix}-0-text": NEW_NOTE,
                f"{prefix}-0-created_by": str(self.volunteer.pk),
            },
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(PersonNote.objects.exists(), "Reading should not allow any writing.")
        self.assertFalse(
            any(formset.has_add_permission for formset in page.context["inline_admin_formsets"]),
            "No blank row should be offered to somebody who may only read.",
        )

    def test_the_related_records_are_shown(self) -> None:
        self._grant(ScopedPersonPermission.FULL_READING)
        self._create_note_by_fitzroy_resident()
        Interaction.objects.create(
            person=self.resident,
            author=self.fitzroy_resident,
            method=Interaction.METHOD_DOOR_KNOCK,
            note=INTERACTION_NOTE,
        )
        tag = Tag.objects.create(name="Street stall host")
        self.resident.tags.add(tag)
        membership_type = MembershipType.objects.create(name="Concession membership")
        Membership.objects.create(
            person=self.resident, type=membership_type, started_at=timezone.now()
        )

        response = self.client.get(_get_change_url(self.resident))

        for text in (EXISTING_NOTE, INTERACTION_NOTE, tag.name, membership_type.name):
            self.assertContains(response, text)
        self.assertNotContains(
            response,
            self.fitzroy_resident.email,
            msg_prefix="The author of the note and interaction lies outside the grant.",
        )


class FullWritingTest(PeoplePermissionsAdminTestCase):
    def _submit(self, **changes: str):
        data = extract_change_form_data(self.client.get(_get_change_url(self.resident)))
        data.update(changes)
        return self.client.post(_get_change_url(self.resident), data)

    def test_a_full_writer_is_shown_every_field_without_a_separate_grant(self) -> None:
        self._grant(ScopedPersonPermission.FULL_WRITING)

        response = self.client.get(_get_change_url(self.resident))

        self.assertContains(response, RESIDENT_EMAIL)
        self.assertContains(response, "field-date_of_birth")

    def test_a_full_writer_can_save_a_change(self) -> None:
        self._grant(ScopedPersonPermission.FULL_WRITING)

        response = self._submit(first_name=CHANGED_FIRST_NAME)

        self.assertEqual(response.status_code, 302, "The change should be saved.")
        self.resident.refresh_from_db()
        self.assertEqual(self.resident.first_name, CHANGED_FIRST_NAME)

    def test_the_email_address_and_system_fields_cannot_be_changed(self) -> None:
        self._grant(ScopedPersonPermission.FULL_WRITING)

        # A browser could submit these fields even though the form does not offer them.
        self._submit(email=ATTACKER_EMAIL, is_superuser="on", is_staff="on")

        self.resident.refresh_from_db()
        self.assertEqual(
            self.resident.email,
            RESIDENT_EMAIL,
            "Changing the email address would let the writer take over the account "
            "through a password reset.",
        )
        self.assertFalse(self.resident.is_superuser)
        self.assertFalse(self.resident.is_staff)

    def test_the_form_offers_none_of_the_protected_fields(self) -> None:
        self._grant(ScopedPersonPermission.FULL_WRITING)

        response = self.client.get(_get_change_url(self.resident))

        editable_fields = response.context["adminform"].form.fields
        self.assertIn(
            "first_name",
            editable_fields,
            "A full writer should be able to change the ordinary fields, or this test would "
            "pass merely because the form offers nothing at all.",
        )
        for field in people_permissions.SCOPED_PROTECTED_FIELDS:
            self.assertNotIn(field, editable_fields, f"A scoped writer must never change {field}.")
        self.assert_claim_has_checkmark(
            module=people_permissions,
            declaration="SCOPED_PROTECTED_FIELDS:",
            stems=("scoped writer", "never"),
        )

    def test_the_password_cannot_be_changed(self) -> None:
        self._grant(ScopedPersonPermission.FULL_WRITING)

        response = self.client.get(
            reverse("admin:auth_user_password_change", args=[self.resident.pk])
        )

        self.assertEqual(response.status_code, 403)


class WritingNotesTest(PeoplePermissionsAdminTestCase):
    def setUp(self) -> None:
        super().setUp()
        self._grant(ScopedPersonPermission.WRITING_NOTES)

    def _submit_with_one_interaction(self, **changes: str):
        data = extract_change_form_data(self.client.get(_get_change_url(self.resident)))
        prefix = "interactions"
        data.update(
            {
                f"{prefix}-TOTAL_FORMS": "1",
                f"{prefix}-0-method": Interaction.METHOD_DOOR_KNOCK,
                f"{prefix}-0-status": "meaningful_interaction",
                f"{prefix}-0-author": str(self.volunteer.pk),
                f"{prefix}-0-note": INTERACTION_NOTE,
            }
        )
        data.update(changes)
        return self.client.post(_get_change_url(self.resident), data)

    def test_a_note_can_be_added_but_the_rest_cannot_be_changed(self) -> None:
        existing = self._create_note_by_fitzroy_resident()
        versions_before = self.resident.history.count()
        prefix = PersonNote._meta.get_field("person").remote_field.get_accessor_name()

        # The existing note is the first row, so the new note is the second. A browser could
        # submit a change to the first, even though that row is read-only.
        response = self._submit_with_one_note(
            self.resident,
            self.volunteer,
            first_name=CHANGED_FIRST_NAME,
            **{
                f"{prefix}-TOTAL_FORMS": "2",
                f"{prefix}-0-id": str(existing.pk),
                f"{prefix}-0-text": INTERACTION_NOTE,
                f"{prefix}-1-text": NEW_NOTE,
                f"{prefix}-1-created_by": str(self.volunteer.pk),
            },
        )

        self.assertEqual(response.status_code, 302, "The note should be saved.")
        self.assertCountEqual(
            PersonNote.objects.filter(person=self.resident).values_list("text", "created_by"),
            [(EXISTING_NOTE, self.fitzroy_resident.pk), (NEW_NOTE, self.volunteer.pk)],
            "The new note should be added, and the existing one left alone.",
        )
        self.resident.refresh_from_db()
        self.assertEqual(self.resident.first_name, RESIDENT_FIRST_NAME)
        self.assertEqual(
            self.resident.history.count(),
            versions_before,
            "Adding a note should not record a change to the person.",
        )

    def test_an_interaction_can_be_logged(self) -> None:
        response = self._submit_with_one_interaction()

        self.assertEqual(response.status_code, 302, "The interaction should be saved.")
        interaction = Interaction.objects.get(person=self.resident)
        self.assertEqual(interaction.note, INTERACTION_NOTE)
        self.assertEqual(interaction.author, self.volunteer)

    def test_the_person_is_left_as_it_was(self) -> None:
        versions_before = self.resident.history.count()

        self._submit_with_one_interaction(first_name=CHANGED_FIRST_NAME)

        self.resident.refresh_from_db()
        self.assertEqual(self.resident.first_name, RESIDENT_FIRST_NAME)
        self.assertEqual(
            self.resident.history.count(),
            versions_before,
            "Saving the person would record a change in its history that nobody made.",
        )

    def test_the_confirmation_does_not_reveal_the_email_address(self) -> None:
        response = self._submit_with_one_interaction()

        messages = [str(message) for message in response.wsgi_request._messages]
        self.assertTrue(messages)
        self.assertFalse(any(RESIDENT_EMAIL in message for message in messages), messages)


class GlobalPermissionsTest(PeoplePermissionsAdminTestCase):
    def test_staff_with_the_view_permission_still_see_everybody_in_full(self) -> None:
        self.volunteer.user_permissions.add(Permission.objects.get(codename="view_person"))

        response = self.client.get(reverse("admin:underground_crm_person_changelist"))

        self.assertContains(response, RESIDENT_FIRST_NAME)
        self.assertContains(response, FITZROY_FIRST_NAME)
        self.assertContains(response, self.resident.partial_email_address)

    def test_the_minimal_fieldsets_hold_exactly_the_minimal_fields(self) -> None:
        # These are the comments being verified. The stems allow a little rewording. If a
        # comment is deleted deliberately, then its part of this test can be deleted too.
        self.assert_claim_has_checkmark(
            module=people_permissions,
            declaration="MINIMAL_PERSON_READING_FIELDS",
            stems=("field", "read", "minimal"),
        )
        self.assert_claim_has_checkmark(
            module=underground_admin,
            declaration="minimal_fieldsets =",
            stems=("MINIMAL_PERSON_READING_FIELDS",),
        )

        self.assertCountEqual(
            flatten_fieldsets(admin.site._registry[Person].minimal_fieldsets),
            people_permissions.MINIMAL_PERSON_READING_FIELDS,
            "The comment above minimal_fieldsets says that it holds each minimal field once.",
        )

        self._grant(ScopedPersonPermission.MINIMAL_READING)
        response = self.client.get(_get_change_url(self.resident))

        self.assertCountEqual(
            flatten_fieldsets(response.context["adminform"].fieldsets),
            people_permissions.MINIMAL_PERSON_READING_FIELDS,
            "The comment above MINIMAL_PERSON_READING_FIELDS says that these are the fields "
            "shown to staff who may only read a person minimally, as this volunteer may.",
        )

    def test_the_person_page_calls_its_permissions_global(self) -> None:
        superuser = Person.objects.create_superuser(email="kiri.walker@example.com")
        self.client.force_login(superuser)

        with translation.override("en"):
            response = self.client.get(_get_change_url(self.resident))

        self.assertContains(
            response,
            "Global person permissions",
            msg_prefix="The heading should say that these permissions apply to everybody, "
            "unlike those granted on a filter.",
        )

    def test_the_group_form_does_not_offer_the_filter_permissions(self) -> None:
        superuser = Person.objects.create_superuser(
            email="kiri.walker@example.com", password=PASSWORD
        )
        self.client.force_login(superuser)

        response = self.client.get(reverse("admin:auth_group_add"))

        for permission in ScopedPersonPermission:
            name = Permission.objects.get(codename=permission).name
            self.assertNotContains(response, name)


class ObjectPermissionsPageTest(PeoplePermissionsAdminTestCase):
    """This covers guardian's "Object permissions" page of a filter, where grants are made."""

    def setUp(self) -> None:
        super().setUp()
        superuser = Person.objects.create_superuser(email="kiri.walker@example.com")
        self.client.force_login(superuser)
        self.url = reverse(
            "admin:underground_crm_peoplefilter_permissions", args=[self.lives_in_brunswick.pk]
        )

    def test_the_group_is_chosen_from_a_menu_with_a_button_for_adding_one(self) -> None:
        response = self.client.get(self.url)

        self.assertContains(
            response,
            f'<option value="{self.volunteers.pk}">{self.volunteers.name}</option>',
            html=True,
        )
        self.assertContains(response, reverse("admin:auth_group_add"))

    def test_choosing_a_group_opens_its_permissions(self) -> None:
        response = self.client.post(
            self.url, {"group": str(self.volunteers.pk), "submit_manage_group": "1"}
        )

        self.assertRedirects(
            response,
            reverse(
                "admin:underground_crm_peoplefilter_permissions_manage_group",
                args=[self.lives_in_brunswick.pk, self.volunteers.pk],
            ),
            fetch_redirect_response=False,
        )


class LockedFilterAdminTest(PeoplePermissionsAdminTestCase):
    def setUp(self) -> None:
        super().setUp()
        self._grant(ScopedPersonPermission.FULL_READING)
        self.filter_editor = Person.objects.create_user(
            email="tomas.okafor@example.com", password=PASSWORD, is_staff=True
        )
        self.filter_editor.user_permissions.add(
            *Permission.objects.filter(
                codename__in=["view_peoplefilter", "change_peoplefilter", "delete_peoplefilter"]
            )
        )
        self.filter_admin = admin.site._registry[PeopleFilter]

    def _build_request_by(self, user: Person):
        request = RequestFactory().get("/")
        request.user = Person.objects.get(pk=user.pk)
        return request

    def test_a_filter_with_a_grant_is_for_superusers_to_change(self) -> None:
        request = self._build_request_by(self.filter_editor)

        self.assertFalse(self.filter_admin.has_change_permission(request, self.lives_in_brunswick))
        self.assertFalse(self.filter_admin.has_delete_permission(request, self.lives_in_brunswick))

        superuser = Person.objects.create_superuser(email="kiri.walker@example.com")
        self.assertTrue(
            self.filter_admin.has_change_permission(
                self._build_request_by(superuser), self.lives_in_brunswick
            )
        )

    def test_a_filter_without_grants_remains_editable(self) -> None:
        lives_in_fitzroy = PeopleFilter.objects.create(
            name="Lives in Fitzroy",
            criteria={
                "logic": "AND",
                "rules": [{"field": "home_address__city", "operator": "exact", "value": FITZROY}],
            },
        )

        self.assertTrue(
            self.filter_admin.has_change_permission(
                self._build_request_by(self.filter_editor), lives_in_fitzroy
            )
        )

    def test_only_superusers_may_open_the_grants_page(self) -> None:
        url = reverse(
            "admin:underground_crm_peoplefilter_permissions", args=[self.lives_in_brunswick.pk]
        )
        self.client.force_login(self.filter_editor)

        response = self.client.get(url)

        self.assertEqual(
            response.status_code,
            403,
            "Whoever could grant permissions on a filter could grant themselves access to "
            "anybody.",
        )
        self.client.force_login(Person.objects.create_superuser(email="kiri.walker@example.com"))
        self.assertEqual(self.client.get(url).status_code, 200)


class AdministratorTest(PeoplePermissionsAdminTestCase):
    """Nothing is granted on any filter here, so the is_admin flag alone gives the access."""

    def setUp(self) -> None:
        super().setUp()
        self.administrator = Person.objects.create_user(
            email="kiri.walker@example.com", password=PASSWORD, is_staff=True, is_admin=True
        )
        self.client.force_login(self.administrator)

    def _allow_changing_every_person(self, user: Person) -> None:
        user.user_permissions.add(
            *Permission.objects.filter(codename__in=["view_person", "change_person"])
        )

    def test_the_list_holds_everybody_with_masked_email_addresses(self) -> None:
        response = self.client.get(reverse("admin:underground_crm_person_changelist"))

        self.assertContains(response, RESIDENT_FIRST_NAME)
        self.assertContains(response, FITZROY_FIRST_NAME)
        self.assertNotContains(response, RESIDENT_EMAIL)

    def test_the_flag_gives_exactly_the_two_permissions(self) -> None:
        held = {
            permission
            for permission in ScopedPersonPermission
            if self.administrator.has_perm(_qualify_codename(permission), self.resident)
        }

        self.assertEqual(held, set(people_permissions.ADMINISTRATOR_PERMISSIONS))

    def test_the_help_text_describes_the_permissions_of_an_administrator(self) -> None:
        # This is the comment being verified. If it is deleted deliberately, then this test can
        # be deleted too.
        self.assert_claim_has_checkmark(
            module=person_module,
            declaration="is_admin = models.BooleanField",
            stems=("ADMINISTRATOR_PERMISSIONS",),
        )

        # These stems identify each permission in the help text, whatever its exact wording.
        stems_by_permission: dict[ScopedPersonPermission, tuple[str, ...]] = {
            ScopedPersonPermission.MINIMAL_READING: ("minimal", "read"),
            ScopedPersonPermission.FULL_READING: ("full", "read"),
            ScopedPersonPermission.WRITING_NOTES: ("note",),
            ScopedPersonPermission.FULL_WRITING: ("full", "writ"),
        }
        for permission, stems in stems_by_permission.items():
            for stem in stems:
                self.assertIn(
                    stem,
                    permission.name.lower(),
                    f"The stems of {permission.name} should come from its name, so that they "
                    "really do identify it.",
                )
        self.assertCountEqual(
            stems_by_permission,
            ScopedPersonPermission,
            "Every permission needs stems, so that the help text is checked for all of them.",
        )
        with translation.override("en"):
            help_text = str(Person._meta.get_field("is_admin").help_text).lower()
        described = {
            permission
            for permission, stems in stems_by_permission.items()
            if all(stem in help_text for stem in stems)
        }

        self.assertEqual(
            described,
            set(people_permissions.ADMINISTRATOR_PERMISSIONS),
            "The comment above is_admin says that the permissions described by its help text are "
            f"implemented using ADMINISTRATOR_PERMISSIONS. The help text is: {help_text}",
        )
        for person in (self.resident, self.fitzroy_resident):
            for permission in ScopedPersonPermission:
                self.assertEqual(
                    self.administrator.has_perm(_qualify_codename(permission), person),
                    permission in described,
                    f"The help text should describe {permission} if, and only if, the flag alone "
                    f"gives it over everybody, {person.first_name} included.",
                )

    def test_an_administrator_can_add_a_note_as_the_help_text_says(self) -> None:
        with translation.override("en"):
            self.assertIn("note", str(Person._meta.get_field("is_admin").help_text).lower())

        self._submit_with_one_note(self.fitzroy_resident, self.administrator)

        note = PersonNote.objects.get(person=self.fitzroy_resident)
        self.assertEqual(note.text, NEW_NOTE)
        self.assertEqual(note.created_by, self.administrator)

    def test_staff_without_the_flag_hold_nothing(self) -> None:
        for permission in ScopedPersonPermission:
            self.assertFalse(
                self.volunteer.has_perm(_qualify_codename(permission), self.resident),
                f"No filter was granted to this staff member, so {permission} should be refused.",
            )

    def test_a_deactivated_administrator_holds_nothing(self) -> None:
        self.administrator.is_active = False
        self.administrator.save()
        administrator = Person.objects.get(pk=self.administrator.pk)

        self.assertFalse(people_permissions.has_any_grant(administrator))
        self.assertFalse(people_permissions.get_people_readable_by_user(administrator).exists())

    def test_an_administrator_can_still_be_granted_more_through_a_filter(self) -> None:
        permission = _qualify_codename(ScopedPersonPermission.FULL_READING)
        assign_perm(permission, self.administrator, self.lives_in_brunswick)

        self.assertTrue(self.administrator.has_perm(permission, self.resident))
        self.assertFalse(self.administrator.has_perm(permission, self.fitzroy_resident))

    def test_an_administrator_can_log_an_interaction_but_not_edit_the_person(self) -> None:
        url = _get_change_url(self.fitzroy_resident)
        data = extract_change_form_data(self.client.get(url))
        data.update(
            {
                "interactions-TOTAL_FORMS": "1",
                "interactions-0-method": Interaction.METHOD_DOOR_KNOCK,
                "interactions-0-status": "meaningful_interaction",
                "interactions-0-author": str(self.administrator.pk),
                "interactions-0-note": INTERACTION_NOTE,
                "first_name": CHANGED_FIRST_NAME,
            }
        )

        self.client.post(url, data)

        interaction = Interaction.objects.get(person=self.fitzroy_resident)
        self.assertEqual(interaction.note, INTERACTION_NOTE)
        self.fitzroy_resident.refresh_from_db()
        self.assertEqual(self.fitzroy_resident.first_name, FITZROY_FIRST_NAME)

    def test_only_a_superuser_can_make_somebody_an_administrator(self) -> None:
        self._allow_changing_every_person(self.administrator)
        superuser = Person.objects.create_superuser(email="tomas.okafor@example.com")
        person_admin = admin.site._registry[Person]
        for user, may_bestow in ((self.administrator, False), (superuser, True)):
            with self.subTest(user=user.email):
                request = RequestFactory().post("/")
                request.user = Person.objects.get(pk=user.pk)
                candidate = Person.objects.get(pk=self.resident.pk)
                readonly_fields = person_admin.get_readonly_fields(request, candidate)
                for field in people_permissions.SUPERUSER_ONLY_FIELDS:
                    self.assertEqual(
                        field not in readonly_fields,
                        may_bestow,
                        f"Only a superuser should be offered {field} as an editable field.",
                    )
                    setattr(candidate, field, True)
                candidate.is_staff = True

                person_admin.save_model(request, candidate, form=None, change=True)

                self.resident.refresh_from_db()
                self.assertTrue(
                    self.resident.is_staff, "Anyone who may change every person may make staff."
                )
                for field in people_permissions.SUPERUSER_ONLY_FIELDS:
                    self.assertEqual(getattr(self.resident, field), may_bestow, field)
        self.assert_claim_has_checkmark(
            module=people_permissions,
            declaration="SUPERUSER_ONLY_FIELDS:",
            stems=("only a superuser",),
        )

    def test_the_computed_fields_are_only_displayed(self) -> None:
        self._allow_changing_every_person(self.administrator)

        response = self.client.get(_get_change_url(self.resident))

        editable_fields = response.context["adminform"].form.fields
        self.assertIn(
            "first_name",
            editable_fields,
            "This administrator may change every person, so the form should offer the "
            "ordinary fields; otherwise this test would pass merely because it offers nothing.",
        )
        for field in people_permissions.COMPUTED_MINIMAL_FIELDS:
            self.assertNotIn(field, editable_fields, f"{field} is computed, so not editable.")
        self.assert_claim_has_checkmark(
            module=people_permissions,
            declaration="COMPUTED_MINIMAL_FIELDS:",
            stems=("computed", "display"),
        )

    def test_saving_a_historical_version_does_not_restore_the_role(self) -> None:
        self._allow_changing_every_person(self.administrator)
        request = RequestFactory().post("/")
        request.user = Person.objects.get(pk=self.administrator.pk)
        # Reverting saves an instance holding the old values, such as this former administrator's.
        former_version = Person.objects.get(pk=self.resident.pk)
        former_version.is_admin = True

        admin.site._registry[Person].save_model(request, former_version, form=None, change=True)

        self.resident.refresh_from_db()
        self.assertFalse(self.resident.is_admin)


class UnsuitableObjectTest(PeoplePermissionsAdminTestCase):
    def test_checking_one_of_the_permissions_without_a_person_logs_a_warning(self) -> None:
        with self.assertLogs(people_permissions.logger, level="WARNING"):
            self.volunteer.has_perm(_qualify_codename(ScopedPersonPermission.FULL_READING))

    def test_ordinary_permission_checks_log_nothing(self) -> None:
        with self.assertNoLogs(people_permissions.logger, level="WARNING"):
            self.volunteer.has_perm("underground_crm.view_person")
            self.volunteer.has_perm(
                _qualify_codename(ScopedPersonPermission.FULL_READING), self.lives_in_brunswick
            )


# These are the coordinates of the Brunswick resident's house, as Addressr would geocode them.
BRUNSWICK_LATITUDE = Decimal("-37.766912")
BRUNSWICK_LONGITUDE = Decimal("144.961734")
# G-NAF grades a geocode on the property itself from 1 to 3.
PRECISE_RELIABILITY = 2


class PeopleFilterForGrantHoldersTest(PeoplePermissionsAdminTestCase):
    """Somebody granted permissions on a filter can find it, view it, list the people it
    matches and map them, but only ever sees the people they may read."""

    def setUp(self) -> None:
        super().setUp()
        self.lives_in_fitzroy = PeopleFilter.objects.create(
            name="Lives in Fitzroy",
            criteria={
                "logic": "AND",
                "rules": [{"field": "home_address__city", "operator": "exact", "value": FITZROY}],
            },
        )
        self.lives_in_victoria = PeopleFilter.objects.create(
            name="Lives in Victoria",
            criteria={
                "logic": "AND",
                "rules": [{"field": "home_address__state", "operator": "exact", "value": "VIC"}],
            },
        )
        address = self.resident.home_address
        address.latitude = BRUNSWICK_LATITUDE
        address.longitude = BRUNSWICK_LONGITUDE
        address.geocode_reliability = PRECISE_RELIABILITY
        address.save()

    def _get_evaluation(self, people_filter: PeopleFilter):
        return self.client.get(
            reverse("admin:underground_crm_peoplefilter_evaluate", args=[people_filter.pk])
        )

    def _get_markers(self, people_filter: PeopleFilter) -> list[dict]:
        response = self.client.get(
            reverse("admin:underground_crm_peoplefilter_map", args=[people_filter.pk])
        )
        self.assertEqual(response.status_code, 200)
        return response.context["markers"]

    def test_the_list_holds_only_the_filters_granted(self) -> None:
        self._grant(ScopedPersonPermission.MINIMAL_READING)

        response = self.client.get(reverse("admin:underground_crm_peoplefilter_changelist"))

        self.assertContains(response, self.lives_in_brunswick.name)
        self.assertNotContains(response, self.lives_in_fitzroy.name)

    def test_a_filter_granted_only_to_be_viewed_is_listed(self) -> None:
        assign_perm("underground_crm.view_peoplefilter", self.volunteers, self.lives_in_fitzroy)

        response = self.client.get(reverse("admin:underground_crm_peoplefilter_changelist"))

        self.assertContains(response, self.lives_in_fitzroy.name)

    def test_the_filter_can_be_viewed_but_not_changed(self) -> None:
        self._grant(ScopedPersonPermission.MINIMAL_READING)
        url = reverse(
            "admin:underground_crm_peoplefilter_change", args=[self.lives_in_brunswick.pk]
        )

        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(
            self.client.post(url, {"name": "Lives anywhere"}).status_code,
            403,
            "A filter that decides permissions may be changed only by a superuser.",
        )

    def test_a_viewer_sees_the_criteria_in_a_locked_query_builder(self) -> None:
        self._grant(ScopedPersonPermission.MINIMAL_READING)
        url = reverse(
            "admin:underground_crm_peoplefilter_change", args=[self.lives_in_brunswick.pk]
        )

        response = self.client.get(url)

        # The query builder's script draws the criteria from this textarea, using the labels
        # in its data attributes. The textarea being disabled tells it to lock every control.
        [textarea] = BeautifulSoup(response.content, "html.parser").select(
            "textarea.query-builder-source"
        )
        self.assertTrue(textarea.has_attr("disabled"))
        self.assertEqual(json.loads(textarea.text), self.lives_in_brunswick.criteria)
        self.assertIn("query_builder.js", str(response.context["media"]))

    def test_a_filter_not_granted_cannot_be_evaluated(self) -> None:
        self._grant(ScopedPersonPermission.MINIMAL_READING)

        self.assertEqual(self._get_evaluation(self.lives_in_fitzroy).status_code, 403)

    def test_the_evaluation_shows_minimal_columns_alone(self) -> None:
        self._grant(ScopedPersonPermission.MINIMAL_READING)

        response = self._get_evaluation(self.lives_in_brunswick)

        self.assertContains(response, RESIDENT_FIRST_NAME)
        self.assertContains(response, self.resident.partial_email_address)
        self.assertNotContains(response, RESIDENT_EMAIL)
        self.assertNotContains(
            response, "Donations", msg_prefix="Donations are beyond minimal reading."
        )

    def test_the_evaluation_leaves_out_people_the_user_may_not_read(self) -> None:
        # Victoria takes in Fitzroy, but the volunteer may read only people in Brunswick.
        self._grant(ScopedPersonPermission.MINIMAL_READING)
        assign_perm("underground_crm.view_peoplefilter", self.volunteers, self.lives_in_victoria)

        response = self._get_evaluation(self.lives_in_victoria)

        self.assertEqual(list(response.context["people"]), [self.resident])

    def test_minimal_reading_maps_an_approximate_location(self) -> None:
        self._grant(ScopedPersonPermission.MINIMAL_READING)

        [marker] = self._get_markers(self.lives_in_brunswick)

        self.assertTrue(marker["is_approximate"])
        self.assertNotEqual(
            (marker["latitude"], marker["longitude"]),
            (float(BRUNSWICK_LATITUDE), float(BRUNSWICK_LONGITUDE)),
            "The exact coordinates would reveal the house.",
        )
        [person] = marker["people"]
        self.assertEqual(person["address"], self.resident.neighborhood)
        self.assertNotIn(BRUNSWICK_STREET, str(marker))

    def test_full_reading_maps_the_exact_location(self) -> None:
        self._grant(ScopedPersonPermission.FULL_READING)

        [marker] = self._get_markers(self.lives_in_brunswick)

        self.assertFalse(marker["is_approximate"])
        self.assertEqual(
            (marker["latitude"], marker["longitude"]),
            (float(BRUNSWICK_LATITUDE), float(BRUNSWICK_LONGITUDE)),
        )
        self.assertIn(BRUNSWICK_STREET, marker["people"][0]["address"])
