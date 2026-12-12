"""
Tests for the "Pending members" filter, which a migration seeds on every installation.
Who counts as emailable is tested in test_emailable_people_filters.
"""

import datetime
import importlib
import zoneinfo

import django.test
from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection

from underground_crm.models import (
    Membership,
    MembershipType,
    PeopleFilter,
)
from underground_crm.test.verified_comments import VerifiedCommentMixin

# A module whose name starts with a digit cannot be imported with an import statement.
migration = importlib.import_module("underground_email.migrations.0019_pending_members_filter")

Person = get_user_model()

JOINED_AT = datetime.datetime(2026, 11, 3, 19, 45, tzinfo=zoneinfo.ZoneInfo("Australia/Melbourne"))


def _get_matched_emails(people_filter: PeopleFilter) -> set[str]:
    return set(people_filter.apply(Person.objects.all()).values_list("email", flat=True))


def _join(person: Person, membership_type: MembershipType, *, is_approved: bool) -> None:
    Membership.objects.create(
        person=person, type=membership_type, started_at=JOINED_AT, is_approved=is_approved
    )


class PendingMembersFilterTest(VerifiedCommentMixin, django.test.TestCase):
    """The test database is built by the migrations, so the seeded filters are there."""

    def setUp(self) -> None:
        self.pending_members = PeopleFilter.objects.get(name=migration.PENDING_MEMBERS_FILTER_NAME)
        self.fusion, _ = MembershipType.objects.get_or_create(name="Fusion Party")
        self.branch, _ = MembershipType.objects.get_or_create(name="Northcote Branch")

    @staticmethod
    def _create_emailable_person(email: str, **fields) -> Person:
        return Person.objects.create_user(email=email, email_opt_in=True, **fields)

    def test_the_seeded_filter_embeds_emailable_addresses(self) -> None:
        emailable_addresses = PeopleFilter.objects.get(
            name=migration.seed_migration.EMAILABLE_ADDRESSES_FILTER_NAME
        )

        self.assertEqual(self.pending_members.description, migration.PENDING_MEMBERS_DESCRIPTION)
        self.assertEqual(self.pending_members.get_embedded_filter_ids(), {emailable_addresses.pk})

    def test_matches_emailable_applicants_of_any_type(self) -> None:
        fusion_applicant = self._create_emailable_person("mei.lin.tran@example.com")
        branch_applicant = self._create_emailable_person("kofi.mensah@example.com")
        _join(fusion_applicant, self.fusion, is_approved=False)
        _join(branch_applicant, self.branch, is_approved=False)

        self.assertEqual(
            _get_matched_emails(self.pending_members),
            {fusion_applicant.email, branch_applicant.email},
        )

    def test_excludes_approved_members_lapsed_and_unemailable_applicants(self) -> None:
        approved_member = self._create_emailable_person("isabella.rossi@example.com")
        _join(approved_member, self.fusion, is_approved=True)
        suspended_applicant = self._create_emailable_person("farid.haddad@example.com")
        _join(suspended_applicant, self.fusion, is_approved=False)
        Membership.objects.filter(person=suspended_applicant).update(suspended_at=JOINED_AT)
        unsubscribed_applicant = self._create_emailable_person(
            "grace.whitlock@example.com", unsubscribed_at=JOINED_AT
        )
        _join(unsubscribed_applicant, self.fusion, is_approved=False)

        self.assertEqual(
            _get_matched_emails(self.pending_members),
            set(),
            "Each of these people either holds an approved membership, has had their "
            "application suspended, or has unsubscribed and so is not emailable.",
        )

    def test_nothing_is_created_without_emailable_addresses(self) -> None:
        PeopleFilter.objects.filter(
            name__in=(
                migration.PENDING_MEMBERS_FILTER_NAME,
                migration.seed_migration.EMAILABLE_ADDRESSES_FILTER_NAME,
            )
        ).delete()

        # The editor is not entered as a context, because SQLite forbids that in a transaction.
        migration.create_pending_members_filter(apps, connection.schema_editor())

        self.assertFalse(
            PeopleFilter.objects.filter(name=migration.PENDING_MEMBERS_FILTER_NAME).exists()
        )
        self.assert_claim_has_checkmark(
            module=migration, declaration="if emailable_addresses is None:", stems=("not created",)
        )

    def test_running_again_creates_no_duplicates(self) -> None:
        filters_before = set(PeopleFilter.objects.values_list("pk", flat=True))

        migration.create_pending_members_filter(apps, connection.schema_editor())

        self.assertEqual(set(PeopleFilter.objects.values_list("pk", flat=True)), filters_before)
