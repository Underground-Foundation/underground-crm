import secrets

import django.test

from underground_crm.account_adapters import PersonAccountAdapter
from underground_crm.models import Person
from underground_crm.test.history_queries import get_history_queries


class PersonAccountAdapterTest(django.test.TestCase):
    def setUp(self) -> None:
        self.person = Person.objects.create(
            email="tama.ngata@example.org", first_name="Tama", last_name="Ngata"
        )
        self.person.set_password(secrets.token_urlsafe())
        self.person.save()

    def test_setting_a_password_leaves_the_history_unread_and_unchanged(self) -> None:
        new_password = secrets.token_urlsafe()

        self.assertEqual(
            get_history_queries(
                lambda: PersonAccountAdapter().set_password(self.person, new_password)
            ),
            [],
            "The adapter saves the password alone, which the history leaves out.",
        )
        self.person.refresh_from_db()
        self.assertTrue(self.person.check_password(new_password))
