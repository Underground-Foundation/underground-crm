import secrets

import django.test
from django.contrib.auth.models import update_last_login
from django.db import connection
from django.test.utils import CaptureQueriesContext
from simple_history.utils import get_history_model_for_model

from underground_crm.models import Person
from underground_crm.models import person as person_module
from underground_crm.models.person import PERSON_FIELDS_LEFT_OUT_OF_HISTORY
from underground_crm.test.verified_comments import VerifiedCommentMixin


class TrackedChangeHistoryTest(VerifiedCommentMixin, django.test.TestCase):
    def setUp(self) -> None:
        self.person = Person.objects.create(
            email="ngaio.marsh@example.org", first_name="Ngaio", last_name="Marsh"
        )
        self.person.set_password(secrets.token_urlsafe())
        self.person.save()
        self.versions_before = self.person.history.count()

    def assert_versions_added(self, expected: int, message: str) -> None:
        self.assertEqual(self.person.history.count() - self.versions_before, expected, message)

    def test_the_claim_about_logging_in_and_passwords_is_marked(self) -> None:
        self.assert_claim_is_marked(
            module=person_module,
            declaration="PERSON_FIELDS_LEFT_OUT_OF_HISTORY = ",
            stems=("password", "log"),
        )

    def test_the_history_has_no_column_for_the_excluded_fields(self) -> None:
        history_model = get_history_model_for_model(Person)
        history_fields = {field.name for field in history_model._meta.get_fields()}
        for field_name in PERSON_FIELDS_LEFT_OUT_OF_HISTORY:
            with self.subTest(field_name):
                self.assertNotIn(field_name, history_fields)

    def test_logging_in_writes_no_version(self) -> None:
        update_last_login(sender=None, user=self.person)
        self.assert_versions_added(0, "A login only sets last_login, which the history leaves out.")

    def test_logging_in_does_not_read_the_history(self) -> None:
        # A login names the only field that it saves, which is enough to know that the history
        # has nothing to record.
        history_table = get_history_model_for_model(Person)._meta.db_table
        with CaptureQueriesContext(connection) as queries:
            update_last_login(sender=None, user=self.person)
        self.assertEqual(
            [query["sql"] for query in queries if history_table in query["sql"]],
            [],
            "A save that names only fields left out of the history needs no query of it.",
        )

    def test_naming_a_kept_field_writes_one_version(self) -> None:
        self.person.email_opt_in = not self.person.email_opt_in
        self.person.save(update_fields=["email_opt_in"])
        self.assert_versions_added(1, "The save named a field that the history keeps.")

    def test_changing_the_password_writes_no_version(self) -> None:
        # A full save, as the admin's and allauth's password forms make, rather than one that
        # names only the password field.
        self.person.set_password(secrets.token_urlsafe())
        self.person.save()
        self.assert_versions_added(0, "Only the password changed, and the history leaves it out.")

    def test_saving_without_any_change_writes_no_version(self) -> None:
        self.person.save()
        self.assert_versions_added(0, "Nothing changed, although updated_at was set again.")

    def test_changing_a_kept_field_writes_one_version(self) -> None:
        self.person.last_name = "Marsh-Rhodes"
        self.person.save()
        self.assert_versions_added(1, "One save that changes a kept field writes one version.")
        self.assertEqual(self.person.history.first().last_name, self.person.last_name)

    def test_a_kept_change_is_recorded_even_alongside_a_new_password(self) -> None:
        self.person.set_password(secrets.token_urlsafe())
        self.person.preferred_name = "Edith"
        self.person.save()
        self.assert_versions_added(1, "The preferred name changed in the same save.")
        self.assertEqual(self.person.history.first().preferred_name, self.person.preferred_name)

    def test_deleting_still_writes_a_version(self) -> None:
        person_id = self.person.pk
        self.person.delete()
        self.assertEqual(
            get_history_model_for_model(Person).objects.filter(id=person_id).first().history_type,
            "-",
            "Only saves are filtered; a deletion is always recorded.",
        )
