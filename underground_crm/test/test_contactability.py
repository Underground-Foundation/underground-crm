import unittest

import django.test
import dns.resolver
import phonenumbers
from django.conf import settings
from django.core.exceptions import ValidationError
from email_validator import (
    EmailSyntaxError,
    EmailUndeliverableError,
)

from underground_crm.contactability import (
    InvalidPhoneNumberError,
    au_area_code_for_state,
    get_ambiguous_admin_by_full_name,
    get_full_name_options,
    get_validated_domain_name,
    get_validated_email_address,
    parse_address,
    parse_verified_phone_number,
    recover_landline_with_missing_area_code,
    validate_domain_name,
    validate_email_with_deliverability,
    validate_person_email,
)
from underground_crm.test.dns_availability import skip_without_dns


class EmailValidationTest(unittest.TestCase):

    @skip_without_dns
    def test_emailvalidator_with_valid_address(self):
        validate_email_with_deliverability("contact@fusionparty.org.au")

    def test_emailvalidator_with_invalid_address(self):
        thrown = False
        try:
            validate_email_with_deliverability("fusionparty.org.au")
        except EmailSyntaxError:
            thrown = True
        self.assertTrue(thrown)

    def test_emailvalidator_with_invalid_domain(self):
        thrown = False
        try:
            validate_email_with_deliverability("contact@fusionparty")
        except EmailSyntaxError as e:
            thrown = True
        self.assertTrue(thrown)

    @skip_without_dns
    def test_emailvalidator_with_unregistered_address(self):
        thrown = False
        try:
            validate_email_with_deliverability(
                "hello@sssssssssssssssssssssssssssssssssstteaaaaaaaapddddddddddddddddd.com.au"
            )
        except EmailUndeliverableError as e:
            thrown = True
        self.assertTrue(thrown)

    @skip_without_dns
    def test_person_email_validator_accepts_a_deliverable_address(self):
        validate_person_email("contact@fusionparty.org.au")

    @skip_without_dns
    def test_person_email_validator_reports_failures_as_validation_errors(self):
        # Forms only catch ValidationError, so each kind of failure that
        # validate_email_with_deliverability raises must arrive as one.
        failures = {
            "malformed": ("fusionparty.org.au", "invalid"),
            "undeliverable": (
                "hello@sssssssssssssssssssssssssssssssssstteaaaaaaaapddddddddddddddddd.com.au",
                "undeliverable",
            ),
        }
        for description, (email_address, expected_code) in failures.items():
            with self.subTest(description):
                with self.assertRaises(ValidationError) as caught:
                    validate_person_email(email_address)
                self.assertEqual(caught.exception.code, expected_code)

    @skip_without_dns
    def test_get_validated_email_address_returns_address_when_valid(self):
        result = get_validated_email_address("contact@fusionparty.org.au")
        self.assertEqual(result, "contact@fusionparty.org.au")

    def test_get_validated_email_address_returns_none_when_invalid(self):
        result = get_validated_email_address("not-an-email")
        self.assertIsNone(result)

    def test_get_validated_email_address_returns_none_for_empty_string(self):
        result = get_validated_email_address("")
        self.assertIsNone(result)


class DomainValidationTest(unittest.TestCase):

    @skip_without_dns
    def test_domain_with_valid_value(self):
        validate_domain_name("owen.engineer")

    @skip_without_dns
    def test_domain_with_invalid_value(self):
        thrown = False
        try:
            validate_domain_name("ssssssssssssssssssssssssssss.engineer")
        except dns.resolver.NXDOMAIN:
            thrown = True
        self.assertTrue(thrown)

    @skip_without_dns
    def test_get_validated_domain_name_returns_none_when_invalid(self):
        result = get_validated_domain_name("ssssssssssssssssssssssssssss.engineer")
        self.assertIsNone(result)

    def test_get_validated_domain_name_returns_none_for_empty_string(self):
        result = get_validated_domain_name("")
        self.assertIsNone(result)


class PhoneNumberTest(unittest.TestCase):

    # A valid Australian mobile, written the local way and the international way;
    # the two spellings denote the same number.
    VALID_MOBILE_LOCAL = "0412 345 678"
    VALID_MOBILE_INTERNATIONAL = "+61 412 345 678"
    # Parses as a phone number but is a digit group short, so libphonenumber
    # rejects it as invalid.
    PARSEABLE_BUT_INVALID = "0412 345"
    # Cannot be read as a phone number at all — libphonenumber raises rather than
    # returning something invalid.
    UNREADABLE_AS_A_NUMBER = "not a number"
    # Country calling code for the configured default region (AU -> 61).
    EXPECTED_COUNTRY_CODE = phonenumbers.country_code_for_region(settings.PHONE_REGION)

    def test_parse_verified_phone_number_with_valid_au_mobile(self):
        result = parse_verified_phone_number(self.VALID_MOBILE_LOCAL)
        self.assertIsNotNone(result)
        self.assertEqual(result.country_code, self.EXPECTED_COUNTRY_CODE)

    def test_parse_verified_phone_number_with_valid_international(self):
        result = parse_verified_phone_number(self.VALID_MOBILE_INTERNATIONAL)
        self.assertIsNotNone(result)
        self.assertEqual(result.country_code, self.EXPECTED_COUNTRY_CODE)

    def test_parse_verified_phone_number_returns_none_for_empty_string(self):
        self.assertIsNone(parse_verified_phone_number(""))

    def test_parse_verified_phone_number_raises_for_unreadable_value(self):
        with self.assertRaises(InvalidPhoneNumberError):
            parse_verified_phone_number(self.UNREADABLE_AS_A_NUMBER)

    def test_parse_verified_phone_number_raises_for_parseable_but_invalid(self):
        with self.assertRaises(InvalidPhoneNumberError):
            parse_verified_phone_number(self.PARSEABLE_BUT_INVALID)

    def test_invalid_phone_number_error_names_the_offending_value(self):
        with self.assertRaises(InvalidPhoneNumberError) as ctx:
            parse_verified_phone_number(self.PARSEABLE_BUT_INVALID)
        self.assertIn(self.PARSEABLE_BUT_INVALID, str(ctx.exception))

    def test_parse_verified_phone_number_keeps_raw_input(self):
        result = parse_verified_phone_number(self.VALID_MOBILE_LOCAL)
        self.assertEqual(result.raw_input, self.VALID_MOBILE_LOCAL)


class LandlineAreaCodeRecoveryTest(unittest.TestCase):

    # An eight-digit subscriber number with no area code. It is a real
    # fixed-line range under the 03 (VIC/TAS) and 07 (QLD) codes, but not
    # under 02 or 08 — so on its own it is ambiguous, and with the wrong
    # state it is unrecoverable.
    BARE_LOCAL = "5499 3656"

    def test_bare_number_is_invalid_on_its_own(self):
        with self.assertRaises(InvalidPhoneNumberError):
            parse_verified_phone_number(self.BARE_LOCAL)

    def test_state_picks_the_covering_area_code(self):
        recovered = recover_landline_with_missing_area_code(self.BARE_LOCAL, "VIC")
        self.assertIsNotNone(recovered)
        self.assertEqual(
            phonenumbers.format_number(recovered, phonenumbers.PhoneNumberFormat.E164),
            "+61354993656",
        )

    def test_state_full_name_is_accepted(self):
        recovered = recover_landline_with_missing_area_code(self.BARE_LOCAL, "Queensland")
        self.assertEqual(
            phonenumbers.format_number(recovered, phonenumbers.PhoneNumberFormat.E164),
            "+61754993656",
        )

    def test_ambiguous_without_state_is_left_alone(self):
        self.assertIsNone(recover_landline_with_missing_area_code(self.BARE_LOCAL))

    def test_state_without_a_matching_range_is_left_alone(self):
        # 02 5499 xxxx is not an allocated range, so a NSW person with this
        # bare number cannot be repaired.
        self.assertIsNone(recover_landline_with_missing_area_code(self.BARE_LOCAL, "NSW"))

    def test_non_eight_digit_input_is_rejected(self):
        self.assertIsNone(recover_landline_with_missing_area_code("5499 365", "VIC"))
        self.assertIsNone(recover_landline_with_missing_area_code("03 5499 3656", "VIC"))
        self.assertIsNone(recover_landline_with_missing_area_code("", "VIC"))

    def test_au_area_code_for_state(self):
        self.assertEqual(au_area_code_for_state("vic"), "03")
        self.assertEqual(au_area_code_for_state("Western Australia"), "08")
        self.assertEqual(au_area_code_for_state("ACT"), "02")
        self.assertIsNone(au_area_code_for_state(""))
        self.assertIsNone(au_area_code_for_state(None))
        self.assertIsNone(au_area_code_for_state("Aotearoa"))


class NamingTest(django.test.TestCase):
    def test_get_full_name_options_with_single_word(self):
        pairs = list(get_full_name_options("Madonna"))
        self.assertEqual(len(pairs), 1)
        self.assertEqual([("Madonna", None)], pairs)

    def test_get_full_name_options_with_two_words(self):
        pairs = list(get_full_name_options("Tom Smith"))
        self.assertEqual([("Tom", "Smith")], pairs)

    def test_get_full_name_options_with_multi_words(self):
        pairs = list(get_full_name_options("Gregory Charles Windsor Mountbatten"))
        self.assertEqual(
            [
                ("Gregory", "Charles Windsor Mountbatten"),
                ("Gregory Charles", "Windsor Mountbatten"),
                ("Gregory Charles Windsor", "Mountbatten"),
            ],
            pairs,
            msg=f"Unexpected pairs: {pairs}",
        )

    def test_get_ambiguous_admin_by_full_name(self):
        from underground_crm.models import Person

        Person.objects.create(
            email="owen.staff@example.com",
            first_name="Owen",
            last_name="Miller",
            is_admin=False,
            is_staff=True,
        )
        # Create the admin in the middle, so we can be sure that the admin doesn't get selected due to creation time.
        Person.objects.create(
            email="owen.admin@example.com",
            first_name="Owen",
            last_name="Miller",
            is_admin=True,
            is_staff=True,
        )
        Person.objects.create(
            email="owen.peon@example.com",
            first_name="Owen",
            last_name="Miller",
            is_admin=False,
            is_staff=False,
        )
        user = get_ambiguous_admin_by_full_name("Owen Miller")
        self.assertTrue(user)
        self.assertIn(
            "admin",
            user.email,
            msg="It was expected that in ambiguous circumstances, the full-name retrieval should prefer users who are admins",
        )


class AddressTest(unittest.TestCase):
    def test_parse_address_with_venue_unit_and_suburb(self):
        # "701/5 Ovens Street" means Unit 701, 5 Ovens Street
        result = parse_address("Hanging Gardens of Brunswick, 701/5 Ovens Street, Brunswick 3056")
        self.assertIsNotNone(result)
        self.assertEqual(result.line1, "Hanging Gardens of Brunswick")
        self.assertEqual(result.line2, "Unit 701")
        self.assertEqual(result.line3, "5 Ovens Street")
        self.assertEqual(result.city, "Brunswick")
        self.assertEqual(result.postcode, "3056")

    def test_parse_address_unit_without_venue_name(self):
        result = parse_address("701/5 Ovens Street, Brunswick 3056")
        self.assertIsNotNone(result)
        self.assertEqual(result.line1, "Unit 701")
        self.assertEqual(result.line2, "5 Ovens Street")
        self.assertEqual(result.line3, "")
        self.assertEqual(result.city, "Brunswick")
        self.assertEqual(result.postcode, "3056")

    def test_parse_address_without_unit_number(self):
        # A plain street address with no unit prefix should not be split
        result = parse_address("Melbourne Town Hall, 90-130 Swanston Street, Melbourne VIC 3000")
        self.assertIsNotNone(result)
        self.assertEqual(result.line1, "Melbourne Town Hall")
        self.assertEqual(result.line2, "90-130 Swanston Street")
        self.assertEqual(result.line3, "")
        self.assertEqual(result.city, "Melbourne")
        self.assertEqual(result.state, "VIC")
        self.assertEqual(result.postcode, "3000")

    def test_parse_address_without_postcode(self):
        result = parse_address("Hanging Gardens of Brunswick, 701/5 Ovens Street, Brunswick")
        self.assertIsNotNone(result)
        self.assertEqual(result.city, "Brunswick")
        self.assertEqual(result.postcode, "")

    def test_parse_address_returns_none_for_empty_string(self):
        result = parse_address("")
        self.assertIsNone(result)
