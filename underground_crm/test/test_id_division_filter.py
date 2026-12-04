import json
import uuid

import django.test
from django.contrib.auth import get_user_model

from underground_crm.forms.person_filter import PeopleFilterAdminForm
from underground_crm.models import PeopleFilter
from underground_crm.models.filter import (
    ID_DIVIDED_BY_OPERATOR,
    ID_FIELD,
    ID_REMAINDER_KEY,
    LOGIC_ALL,
    LOGIC_NONE,
    MAX_ID_DIVISOR,
    MIN_ID_DIVISOR,
)

Person = get_user_model()

# An A/B/C test of the homepage, with one treatment group for each remainder.
TREATMENT_COUNT = 3
# The example of a finer split, written in hexadecimal as the IDs themselves are: 0x2C is 44.
FINE_DIVISOR = int("2C", 16)
FINE_REMAINDER = 3
# The largest number a UUID can hold, as 32 hexadecimal digits of "f".
LARGEST_UUID_NUMBER = uuid.UUID(hex="f" * 32).int

SUPPORTER_EMAILS = [
    "amelia.nguyen@example.com",
    "lachlan.obrien@example.com",
    "priya.raman@example.com",
    "tom.kowalski@example.com",
    "grace.wiradjuri@example.com",
    "mateo.rossi@example.com",
    "hannah.leung@example.com",
    "oliver.mcdonald@example.com",
    "zara.haddad@example.com",
]


def _id_rule(divisor: int, remainder: int) -> dict:
    # The query builder submits both numbers as the text of its inputs.
    return {
        "field": ID_FIELD,
        "operator": ID_DIVIDED_BY_OPERATOR,
        "value": str(divisor),
        ID_REMAINDER_KEY: str(remainder),
    }


def _matched_emails(logic: str, *rules: dict) -> set[str]:
    people_filter = PeopleFilter(
        name="Homepage treatment under test", criteria={"logic": logic, "rules": list(rules)}
    )
    return set(people_filter.apply(Person.objects.all()).values_list("email", flat=True))


def _id_with_remainder(divisor: int, remainder: int) -> uuid.UUID:
    """Return the largest UUID that leaves the given remainder when divided by the divisor."""
    return uuid.UUID(int=LARGEST_UUID_NUMBER - (LARGEST_UUID_NUMBER - remainder) % divisor)


class IdDivisionFilterTest(django.test.TestCase):
    def setUp(self):
        self.supporters = [
            Person.objects.create_user(email=email, password="password")
            for email in SUPPORTER_EMAILS
        ]

    def _expected_emails(self, divisor: int, remainder: int) -> set[str]:
        """Compute the treatment group in Python, as the reference for the database's answer."""
        return {
            person.email
            for person in Person.objects.all()
            if person.pk.int % divisor == remainder
        }

    def test_each_treatment_group_holds_the_people_whose_id_leaves_its_remainder(self):
        for remainder in range(TREATMENT_COUNT):
            with self.subTest(remainder=remainder):
                self.assertEqual(
                    _matched_emails(LOGIC_ALL, _id_rule(TREATMENT_COUNT, remainder)),
                    self._expected_emails(TREATMENT_COUNT, remainder),
                    "The database should agree with Python's arithmetic on the UUID, "
                    "read as a hexadecimal number.",
                )

    def test_treatment_groups_split_everybody_without_overlapping(self):
        groups = [
            _matched_emails(LOGIC_ALL, _id_rule(TREATMENT_COUNT, remainder))
            for remainder in range(TREATMENT_COUNT)
        ]

        self.assertEqual(set().union(*groups), set(SUPPORTER_EMAILS))
        self.assertEqual(
            sum(len(group) for group in groups),
            len(SUPPORTER_EMAILS),
            "Every person leaves exactly one remainder, so belongs to exactly one group.",
        )

    def test_the_largest_ids_are_divided_exactly(self):
        # A 128-bit number overflows the integers of both databases, and a float would
        # round away its last digits, so the IDs near the top of the range are the ones
        # that would go wrong if the remainder were not worked out digit by digit.
        in_group = Person.objects.create_user(
            id=_id_with_remainder(FINE_DIVISOR, FINE_REMAINDER),
            email="isla.fernandes@example.com",
            password="password",
        )
        in_next_group = Person.objects.create_user(
            id=_id_with_remainder(FINE_DIVISOR, FINE_REMAINDER + 1),
            email="noah.papadopoulos@example.com",
            password="password",
        )

        matched = _matched_emails(LOGIC_ALL, _id_rule(FINE_DIVISOR, FINE_REMAINDER))

        self.assertIn(in_group.email, matched)
        self.assertNotIn(in_next_group.email, matched)
        self.assertEqual(matched, self._expected_emails(FINE_DIVISOR, FINE_REMAINDER))

    def test_none_logic_selects_everybody_outside_the_treatment_group(self):
        self.assertEqual(
            _matched_emails(LOGIC_NONE, _id_rule(TREATMENT_COUNT, 0)),
            set(SUPPORTER_EMAILS) - self._expected_emails(TREATMENT_COUNT, 0),
        )

    def test_a_remainder_the_divisor_cannot_leave_matches_nobody(self):
        self.assertEqual(
            _matched_emails(LOGIC_ALL, _id_rule(TREATMENT_COUNT, TREATMENT_COUNT)),
            set(),
            "No number divided by 3 leaves a remainder of 3, so a rule asking for one "
            "can only have been saved without the form's validation.",
        )


class IdDivisionFormValidationTest(django.test.TestCase):
    @staticmethod
    def _form(*rules: dict) -> PeopleFilterAdminForm:
        return PeopleFilterAdminForm(
            data={
                "name": "Homepage Treatment C",
                "description": "The third group of the homepage A/B/C test.",
                "criteria": json.dumps({"logic": LOGIC_ALL, "rules": list(rules)}),
            }
        )

    def test_accepts_every_remainder_the_divisor_can_leave(self):
        for remainder in range(TREATMENT_COUNT):
            with self.subTest(remainder=remainder):
                form = self._form(_id_rule(TREATMENT_COUNT, remainder))
                self.assertTrue(form.is_valid(), form.errors)

    def test_rejects_a_remainder_as_large_as_the_divisor(self):
        self.assertFalse(self._form(_id_rule(TREATMENT_COUNT, TREATMENT_COUNT)).is_valid())

    def test_rejects_a_divisor_outside_the_allowed_range(self):
        for divisor in (MIN_ID_DIVISOR - 1, MAX_ID_DIVISOR + 1):
            with self.subTest(divisor=divisor):
                self.assertFalse(self._form(_id_rule(divisor, 0)).is_valid())

    def test_rejects_a_missing_remainder(self):
        rule = _id_rule(TREATMENT_COUNT, 0)
        del rule[ID_REMAINDER_KEY]
        self.assertFalse(self._form(rule).is_valid())
