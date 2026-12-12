"""
These tests cover permissions over people granted through saved PeopleFilters
(underground_crm/people_permissions.py): who is covered by a grant, how reading and writing
relate to each other, and which filters are locked against editing.

The scenario throughout is a branch of the party in Brunswick, Victoria. Its volunteers
form a group, "Brunswick volunteers", which is granted permissions on a filter matching
the people whose home is in Brunswick. Neighboring Fitzroy is outside the grant.
"""

import django.test
from django.contrib.auth import get_user_model
from django.contrib.auth.models import (
    Group,
    Permission,
)
from guardian.shortcuts import (
    assign_perm,
    remove_perm,
)

from underground_crm import people_permissions
from underground_crm.models import (
    Address,
    PeopleFilter,
)
from underground_crm.models.filter import (
    EMBEDDED_FILTER_FIELD,
    PeopleFilterGroupPermission,
)
from underground_crm.scoped_person_permission import ScopedPersonPermission
from underground_crm.test.verified_comments import VerifiedCommentMixin

Person = get_user_model()

BRUNSWICK = "Brunswick"
FITZROY = "Fitzroy"
VICTORIA = "VIC"
BRUNSWICK_POSTCODE = "3056"
FITZROY_POSTCODE = "3065"
AUSTRALIA = "AU"


def _qualify_codename(permission: ScopedPersonPermission) -> str:
    return f"{people_permissions.APP_LABEL}.{permission}"


def _build_criteria_for_living_in(suburb: str) -> dict:
    return {
        "logic": "AND",
        "rules": [{"field": "home_address__city", "operator": "exact", "value": suburb}],
    }


class PeopleFilterGrantTestCase(VerifiedCommentMixin, django.test.TestCase):
    def setUp(self) -> None:
        self.volunteers = Group.objects.create(name="Brunswick volunteers")
        self.volunteer = Person.objects.create_user(
            email="aroha.ngata@example.com", password="correct-horse-battery"
        )
        self.volunteer.groups.add(self.volunteers)
        self.lives_in_brunswick = PeopleFilter.objects.create(
            name="Lives in Brunswick", criteria=_build_criteria_for_living_in(BRUNSWICK)
        )
        self.brunswick_resident = self._create_resident("liam.obrien@example.com", BRUNSWICK)
        self.fitzroy_resident = self._create_resident("mei.chen@example.com", FITZROY)

    @staticmethod
    def _create_resident(email: str, suburb: str) -> Person:
        postcode = BRUNSWICK_POSTCODE if suburb == BRUNSWICK else FITZROY_POSTCODE
        address = Address.objects.create(
            line1="19 Carnarvon St", city=suburb, state=VICTORIA, postcode=postcode
        )
        return Person.objects.create_user(email=email, home_address=address)

    def _reload_volunteer(self) -> Person:
        """Reload the volunteer, since permission answers are cached on the user object
        for the length of a request."""
        return Person.objects.get(pk=self.volunteer.pk)


class PeopleCoveredByAGrantTest(PeopleFilterGrantTestCase):
    def test_a_grant_covers_whoever_the_filter_matches(self) -> None:
        assign_perm(
            _qualify_codename(ScopedPersonPermission.FULL_READING),
            self.volunteers,
            self.lives_in_brunswick,
        )

        permitted = people_permissions.get_people_covered_by_permission(
            self._reload_volunteer(), ScopedPersonPermission.FULL_READING
        )

        self.assertEqual(list(permitted), [self.brunswick_resident])

    def test_the_grant_follows_somebody_who_moves_into_the_filter(self) -> None:
        assign_perm(
            _qualify_codename(ScopedPersonPermission.FULL_READING),
            self.volunteers,
            self.lives_in_brunswick,
        )
        volunteer = self._reload_volunteer()
        self.assertFalse(
            volunteer.has_perm(
                _qualify_codename(ScopedPersonPermission.FULL_READING), self.fitzroy_resident
            )
        )

        self.fitzroy_resident.home_address.city = BRUNSWICK
        self.fitzroy_resident.home_address.save()

        self.assertTrue(
            self._reload_volunteer().has_perm(
                _qualify_codename(ScopedPersonPermission.FULL_READING), self.fitzroy_resident
            ),
            "The filter is evaluated when the question is asked, so nothing needs to be "
            "re-synchronized when somebody moves into Brunswick.",
        )

    def test_a_grant_to_one_person_works_like_a_grant_to_their_group(self) -> None:
        volunteer = Person.objects.create_user(email="sione.tuilagi@example.com")
        assign_perm(
            _qualify_codename(ScopedPersonPermission.MINIMAL_READING),
            volunteer,
            self.lives_in_brunswick,
        )

        self.assertTrue(
            volunteer.has_perm(
                _qualify_codename(ScopedPersonPermission.MINIMAL_READING), self.brunswick_resident
            )
        )
        self.assertFalse(
            volunteer.has_perm(
                _qualify_codename(ScopedPersonPermission.MINIMAL_READING), self.fitzroy_resident
            )
        )

    def test_revoking_the_grant_removes_the_access(self) -> None:
        permission = _qualify_codename(ScopedPersonPermission.FULL_READING)
        assign_perm(permission, self.volunteers, self.lives_in_brunswick)
        remove_perm(permission, self.volunteers, self.lives_in_brunswick)

        self.assertFalse(self._reload_volunteer().has_perm(permission, self.brunswick_resident))

    def test_a_deactivated_account_holds_no_grants(self) -> None:
        assign_perm(
            _qualify_codename(ScopedPersonPermission.FULL_READING),
            self.volunteers,
            self.lives_in_brunswick,
        )
        self.volunteer.is_active = False
        self.volunteer.save()

        self.assertFalse(
            self._reload_volunteer().has_perm(
                _qualify_codename(ScopedPersonPermission.FULL_READING), self.brunswick_resident
            )
        )

    def test_the_grant_is_stored_in_the_dedicated_table(self) -> None:
        assign_perm(
            _qualify_codename(ScopedPersonPermission.FULL_READING),
            self.volunteers,
            self.lives_in_brunswick,
        )

        self.assertTrue(
            PeopleFilterGroupPermission.objects.filter(
                group=self.volunteers, content_object=self.lives_in_brunswick
            ).exists(),
            "Guardian should find PeopleFilter's own permission table rather than using "
            "its generic one, whose text object_pk cannot be joined to a UUID efficiently.",
        )

    def test_deleting_the_filter_deletes_its_grants(self) -> None:
        assign_perm(
            _qualify_codename(ScopedPersonPermission.FULL_READING),
            self.volunteers,
            self.lives_in_brunswick,
        )

        self.lives_in_brunswick.delete()

        self.assertFalse(PeopleFilterGroupPermission.objects.filter(group=self.volunteers).exists())


class ReadingAndWritingTest(PeopleFilterGrantTestCase):
    def _get_access_after_granting(
        self, permission: ScopedPersonPermission
    ) -> people_permissions.PersonAccess:
        assign_perm(_qualify_codename(permission), self.volunteers, self.lives_in_brunswick)
        return people_permissions.get_access_to_person(
            self._reload_volunteer(), self.brunswick_resident
        )

    def test_minimal_reading_grants_the_reading_of_notes_and_nothing_more(self) -> None:
        access = self._get_access_after_granting(ScopedPersonPermission.MINIMAL_READING)

        self.assertEqual(
            (
                access.can_read_minimally,
                access.can_read_notes,
                access.can_write_notes,
                access.can_read_fully,
                access.can_write_interactions,
                access.can_write_fully,
            ),
            (True, True, False, False, False, False),
            "Minimal reading shows the notes, but no kind of reading allows any writing.",
        )

    def test_writing_notes_implies_minimal_reading_alone(self) -> None:
        access = self._get_access_after_granting(ScopedPersonPermission.WRITING_NOTES)

        self.assertTrue(access.can_write_interactions)
        self.assertTrue(access.can_write_notes)
        self.assertTrue(
            access.can_read_minimally,
            "Nobody can log an interaction with a person they are not shown at all.",
        )
        self.assertFalse(access.can_read_fully)

    def test_full_writing_implies_full_reading(self) -> None:
        access = self._get_access_after_granting(ScopedPersonPermission.FULL_WRITING)

        self.assertTrue(access.can_write_fully)
        self.assertTrue(access.can_write_interactions)
        self.assertTrue(
            access.can_read_fully,
            "Nobody can edit the fields of a person if they are not shown those fields.",
        )
        self.assert_claim_has_checkmark(
            module=people_permissions,
            declaration="return self.granted_full_reading or self.granted_full_writing",
            stems=("full writ", "full read"),
        )

    def test_people_covered_by_full_reading_include_those_covered_by_full_writing(self) -> None:
        assign_perm(
            _qualify_codename(ScopedPersonPermission.FULL_WRITING),
            self.volunteers,
            self.lives_in_brunswick,
        )

        readable = people_permissions.get_people_covered_by_permission(
            self._reload_volunteer(), ScopedPersonPermission.FULL_READING
        )

        self.assertIn(
            self.brunswick_resident,
            readable,
            "Full writing over a person implies full reading over them.",
        )
        self.assertNotIn(
            self.fitzroy_resident, readable, "The grant covers only residents of Brunswick."
        )

    def test_full_reading_does_not_imply_any_writing(self) -> None:
        access = self._get_access_after_granting(ScopedPersonPermission.FULL_READING)

        self.assertTrue(access.can_read_fully)
        self.assertTrue(access.can_read_notes)
        self.assertFalse(access.can_write_notes)
        self.assertFalse(access.can_write_interactions)
        self.assertFalse(access.can_write_fully)

    def test_grants_on_different_filters_combine(self) -> None:
        lives_in_fitzroy = PeopleFilter.objects.create(
            name="Lives in Fitzroy", criteria=_build_criteria_for_living_in(FITZROY)
        )
        assign_perm(
            _qualify_codename(ScopedPersonPermission.FULL_READING),
            self.volunteers,
            self.lives_in_brunswick,
        )
        assign_perm(
            _qualify_codename(ScopedPersonPermission.MINIMAL_READING),
            self.volunteers,
            lives_in_fitzroy,
        )

        readable = people_permissions.get_people_readable_by_user(self._reload_volunteer())

        self.assertEqual(set(readable), {self.brunswick_resident, self.fitzroy_resident})

    def test_a_ticked_global_permission_grants_nobody(self) -> None:
        # Somebody ticks "Full reading" in the group's ordinary permission box rather than
        # granting it on a filter. Read globally, it would cover every filter at once.
        self.volunteers.permissions.add(
            Permission.objects.get(codename=ScopedPersonPermission.FULL_READING)
        )

        volunteer = self._reload_volunteer()

        self.assertFalse(
            volunteer.has_perm(
                _qualify_codename(ScopedPersonPermission.FULL_READING), self.brunswick_resident
            )
        )
        self.assertFalse(people_permissions.get_people_readable_by_user(volunteer).exists())


class LockedFiltersTest(PeopleFilterGrantTestCase):
    def test_a_filter_without_grants_is_not_locked(self) -> None:
        self.assertNotIn(self.lives_in_brunswick.pk, people_permissions.get_locked_filter_ids())

    def test_a_granted_filter_and_those_it_embeds_are_locked(self) -> None:
        # "Brunswick members" embeds "Lives in Brunswick", so changing the latter would
        # change whom a grant on the former covers.
        brunswick_members = PeopleFilter.objects.create(
            name="Brunswick members",
            criteria={
                "logic": "AND",
                "rules": [
                    {
                        "field": EMBEDDED_FILTER_FIELD,
                        "operator": "in",
                        "value": str(self.lives_in_brunswick.pk),
                    }
                ],
            },
        )
        lives_in_fitzroy = PeopleFilter.objects.create(
            name="Lives in Fitzroy", criteria=_build_criteria_for_living_in(FITZROY)
        )
        assign_perm(
            _qualify_codename(ScopedPersonPermission.FULL_WRITING),
            self.volunteers,
            brunswick_members,
        )

        locked = people_permissions.get_locked_filter_ids()

        self.assertEqual(
            {f.name for f in PeopleFilter.objects.filter(pk__in=locked)},
            {brunswick_members.name, self.lives_in_brunswick.name},
        )
        self.assertNotIn(lives_in_fitzroy.pk, locked)


class NeighborhoodTest(django.test.TestCase):
    def test_the_neighborhood_leaves_out_the_street(self) -> None:
        address = Address.objects.create(
            line1="19 Carnarvon St", city=BRUNSWICK, state=VICTORIA, postcode=BRUNSWICK_POSTCODE
        )
        person = Person.objects.create_user(email="liam.obrien@example.com", home_address=address)

        self.assertEqual(
            person.neighborhood,
            f"{BRUNSWICK}, {VICTORIA} {BRUNSWICK_POSTCODE}, {AUSTRALIA}",
        )

    def test_the_neighborhood_falls_back_like_the_location(self) -> None:
        mailing_address = Address.objects.create(
            line1="PO Box 1066", city=FITZROY, state=VICTORIA, postcode=FITZROY_POSTCODE
        )
        person = Person.objects.create_user(
            email="mei.chen@example.com", mailing_address=mailing_address
        )

        self.assertEqual(
            person.neighborhood,
            f"{FITZROY}, {VICTORIA} {FITZROY_POSTCODE}, {AUSTRALIA}",
            "Person.location falls back to the mailing address when no other is known.",
        )

    def test_somebody_without_an_address_has_no_neighborhood(self) -> None:
        person = Person.objects.create_user(email="sione.tuilagi@example.com")

        self.assertIsNone(person.neighborhood)
