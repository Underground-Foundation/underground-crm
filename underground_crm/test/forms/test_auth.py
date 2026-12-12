import secrets

import django.test

from underground_crm.forms.auth import PersonPasswordChangeForm
from underground_crm.models import Person
from underground_crm.test.history_queries import get_history_queries


class PersonPasswordChangeFormTest(django.test.TestCase):
    def setUp(self) -> None:
        self.person = Person.objects.create(
            email="sarah.walker@example.org", first_name="Sarah", last_name="Walker"
        )
        self.person.set_password(secrets.token_urlsafe())
        self.person.save()

    def test_setting_a_password_leaves_the_history_unread_and_unchanged(self) -> None:
        new_password = secrets.token_urlsafe()
        form = PersonPasswordChangeForm(
            self.person, data={"password1": new_password, "password2": new_password}
        )
        self.assertTrue(form.is_valid(), form.errors)

        self.assertEqual(
            get_history_queries(form.save),
            [],
            "The form saves the password alone, which the history leaves out.",
        )
        self.person.refresh_from_db()
        self.assertTrue(self.person.check_password(new_password))
