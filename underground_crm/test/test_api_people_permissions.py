"""
These tests cover the API's notes and interactions for staff who hold no model permission, only
filter grants (see underground_crm/people_permissions.py). They should see and add exactly what
a person's page in the Django admin lets them see and add.

The scenario is the one in test_people_permissions: the "Brunswick volunteers" group is granted
permissions on a filter matching the people who live in Brunswick, and neighboring Fitzroy is
outside the grant.
"""

from django.urls import reverse
from guardian.shortcuts import assign_perm
from rest_framework import status
from rest_framework.test import APIClient

from underground_crm import people_permissions
from underground_crm.models import (
    Interaction,
    PersonNote,
)
from underground_crm.scoped_person_permission import ScopedPersonPermission
from underground_crm.test.test_people_permissions import (
    PeopleFilterGrantTestCase,
    Person,
    _qualify_codename,
)

NOTE_ABOUT_BRUNSWICK = "Happy to letterbox Sydney Road on Saturday mornings."
NOTE_ABOUT_FITZROY = "Asked for a corflute for the front fence."
NEW_NOTE = "Called back about the Moreland council forum; will attend."
INTERACTION_NOTE = "Talked about the bike lanes on Lygon Street."


class ScopedAPITest(PeopleFilterGrantTestCase):
    client_class = APIClient

    def setUp(self) -> None:
        super().setUp()
        self.volunteer.is_staff = True
        self.volunteer.save()
        self.coordinator = Person.objects.create_user(email="priya.raman@example.com")
        self.brunswick_note = PersonNote.objects.create(
            person=self.brunswick_resident, text=NOTE_ABOUT_BRUNSWICK
        )
        self.fitzroy_note = PersonNote.objects.create(
            person=self.fitzroy_resident, text=NOTE_ABOUT_FITZROY
        )
        self.brunswick_interaction = Interaction.objects.create(
            person=self.brunswick_resident,
            method=Interaction.METHOD_DOOR_KNOCK,
            note=INTERACTION_NOTE,
        )
        self.fitzroy_interaction = Interaction.objects.create(
            person=self.fitzroy_resident,
            method=Interaction.METHOD_DOOR_KNOCK,
            note=INTERACTION_NOTE,
        )

    def _grant(self, permission: ScopedPersonPermission) -> None:
        assign_perm(_qualify_codename(permission), self.volunteers, self.lives_in_brunswick)
        # Django REST framework authenticates a fresh copy of the volunteer for each request,
        # so the permission caches kept on the user object are never stale here.
        self.client.force_authenticate(user=self._reload_volunteer())

    def _list_ids(self, endpoint: str) -> set[str]:
        response = self.client.get(reverse(endpoint))
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        return {record["id"] for record in response.json()}

    def _post_note(self, person: Person):
        return self.client.post(
            reverse("note-list"),
            {"person": str(person.pk), "text": NEW_NOTE, "created_by": str(self.coordinator.pk)},
        )


class ScopedReadingTest(ScopedAPITest):
    def test_minimal_reading_lists_the_notes_about_people_in_the_filter(self) -> None:
        self._grant(ScopedPersonPermission.MINIMAL_READING)

        self.assertEqual(
            self._list_ids("note-list"),
            {str(self.brunswick_note.pk)},
            "Minimal reading shows the notes, but only about people who live in Brunswick.",
        )

    def test_minimal_reading_lists_no_interactions(self) -> None:
        self._grant(ScopedPersonPermission.MINIMAL_READING)

        self.assertEqual(
            self._list_ids("interaction-list"),
            set(),
            "The admin shows interactions only to full readers, so the API should too.",
        )

    def test_full_reading_lists_the_interactions_with_people_in_the_filter(self) -> None:
        self._grant(ScopedPersonPermission.FULL_READING)

        self.assertEqual(self._list_ids("interaction-list"), {str(self.brunswick_interaction.pk)})

    def test_a_note_outside_the_filter_cannot_be_fetched(self) -> None:
        self._grant(ScopedPersonPermission.FULL_WRITING)

        response = self.client.get(reverse("note-detail", args=[self.fitzroy_note.pk]))

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_an_administrator_reads_every_note_without_a_grant(self) -> None:
        self.volunteer.is_admin = True
        self.volunteer.save()
        self.client.force_authenticate(user=self._reload_volunteer())

        self.assertEqual(
            self._list_ids("note-list"),
            {str(self.brunswick_note.pk), str(self.fitzroy_note.pk)},
            "Administrators hold minimal reading over everybody (ADMINISTRATOR_PERMISSIONS).",
        )

    def test_a_filter_grant_opens_no_other_endpoint(self) -> None:
        self._grant(ScopedPersonPermission.FULL_WRITING)

        for endpoint in ("tag-list", "engagement-list", "donation-list", "address-list"):
            with self.subTest(endpoint=endpoint):
                response = self.client.get(reverse(endpoint))
                self.assertEqual(
                    response.status_code,
                    status.HTTP_403_FORBIDDEN,
                    "The admin shows none of these on a person's page to scoped staff.",
                )


class ScopedWritingTest(ScopedAPITest):
    def test_writing_notes_adds_a_note_in_the_writers_own_name(self) -> None:
        self._grant(ScopedPersonPermission.WRITING_NOTES)

        response = self._post_note(self.brunswick_resident)

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        note = PersonNote.objects.get(pk=response.json()["id"])
        self.assertEqual(
            note.created_by,
            self.volunteer,
            "The request named the coordinator as author, but scoped writers cannot.",
        )

    def test_writing_notes_cannot_add_a_note_about_somebody_outside_the_filter(self) -> None:
        self._grant(ScopedPersonPermission.WRITING_NOTES)

        response = self._post_note(self.fitzroy_resident)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(PersonNote.objects.filter(text=NEW_NOTE).exists())

    def test_reading_alone_cannot_add_a_note(self) -> None:
        self._grant(ScopedPersonPermission.FULL_READING)

        response = self._post_note(self.brunswick_resident)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(PersonNote.objects.filter(text=NEW_NOTE).exists())

    def test_a_scoped_writer_cannot_change_or_delete_a_note(self) -> None:
        # In the admin, a scoped writer can add notes but cannot edit or delete existing ones.
        self._grant(ScopedPersonPermission.FULL_WRITING)
        url = reverse("note-detail", args=[self.brunswick_note.pk])

        self.assertEqual(
            self.client.patch(url, {"text": NEW_NOTE}).status_code, status.HTTP_403_FORBIDDEN
        )
        self.assertEqual(self.client.delete(url).status_code, status.HTTP_403_FORBIDDEN)
        self.brunswick_note.refresh_from_db()
        self.assertEqual(self.brunswick_note.text, NOTE_ABOUT_BRUNSWICK)


class CoveredPeopleMatchHasPermTest(PeopleFilterGrantTestCase):
    def test_the_people_covered_match_has_perm_for_every_grant(self) -> None:
        # The API lists records with get_people_covered_by_permission, and checks a new record
        # with has_perm. Both should give the same answer for every grant and every question.
        everybody = [self.brunswick_resident, self.fitzroy_resident]
        for granted in ScopedPersonPermission:
            assign_perm(_qualify_codename(granted), self.volunteers, self.lives_in_brunswick)
            for asked in ScopedPersonPermission:
                with self.subTest(granted=granted, asked=asked):
                    volunteer = self._reload_volunteer()
                    covered = set(
                        people_permissions.get_people_covered_by_permission(volunteer, asked)
                    )
                    holding = {
                        person
                        for person in everybody
                        if volunteer.has_perm(_qualify_codename(asked), person)
                    }
                    self.assertEqual(covered, holding)
            self.volunteers.peoplefiltergrouppermission_set.all().delete()
            # get_filters_granted_to_user remembers each user's grants for a short while, so
            # without this the next grant would be checked against the previous one's filters.
            people_permissions.get_filters_granted_to_user.cache.clear()
