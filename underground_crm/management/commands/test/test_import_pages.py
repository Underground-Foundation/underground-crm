import json
import random
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import django.test
from bs4 import BeautifulSoup
from django.conf import settings
from django.core.management.base import CommandError
from django.core.paginator import Paginator
from django.test import SimpleTestCase
from wagtail.models import (
    Page,
    Site,
)

from underground_crm.contactability import get_validated_email_address
from underground_crm.legacy_html import (
    IMAGE_BLOCK,
    RICH_TEXT_BLOCK,
)
from underground_crm.management.commands.import_pages import (
    FALLBACK_HEADING_PREFIXES,
    PAGE_BUILDING_MAP,
    Command,
    build_event_page,
    build_feed_page,
    build_form_page,
    build_registration_page,
    decode_cloudflare_protected_email,
    extract_donation_frequency,
    extract_event_population,
    extract_event_time,
    extract_event_venue,
    extract_form_inputs,
    extract_host_attributes,
    extract_importable_html,
    extract_page_size,
    form_input_block_value,
    get_event_detail_pairs,
    get_host_by_email_address,
    get_page_size_without_next_page,
    is_fallback_heading,
    is_site_root,
    parse_event_datetime,
    restore_cloudflare_protected_email_addresses,
)
from underground_crm.models import (
    FeedPage,
    UndergroundBasicPage,
)
from underground_crm.models.pages import (
    DEFAULT_PAGE_SIZE,
    FormPage,
    RegistrationPage,
)
from underground_crm.test.verified_comments import VerifiedCommentMixin


class TestParseEventDatetime(unittest.TestCase):

    def test_multi_state_label_uses_first_state(self):
        """NSW/ACT/VIC/TAS label resolves to Australia/Sydney via NSW."""
        start, end = parse_event_datetime(
            "        May 16, 2026 at 18:00 - 11pm (NSW/ACT/VIC/TAS timezone)"
        )
        nsw = ZoneInfo("Australia/Sydney")
        self.assertEqual(start, datetime(2026, 5, 16, 18, 0, tzinfo=nsw))
        self.assertEqual(end, datetime(2026, 5, 16, 23, 0, tzinfo=nsw))

    def test_single_state_vic(self):
        start, end = parse_event_datetime("June 1, 2026 at 09:00 - 5pm (VIC timezone)")
        vic = ZoneInfo("Australia/Melbourne")
        self.assertEqual(start, datetime(2026, 6, 1, 9, 0, tzinfo=vic))
        self.assertEqual(end, datetime(2026, 6, 1, 17, 0, tzinfo=vic))

    def test_qld_timezone(self):
        start, end = parse_event_datetime("July 4, 2026 at 14:00 - 6pm (QLD timezone)")
        qld = ZoneInfo("Australia/Brisbane")
        self.assertEqual(start, datetime(2026, 7, 4, 14, 0, tzinfo=qld))
        self.assertEqual(end, datetime(2026, 7, 4, 18, 0, tzinfo=qld))

    def test_wa_timezone(self):
        start, end = parse_event_datetime("March 15, 2026 at 10:00 - 2pm (WA timezone)")
        wa = ZoneInfo("Australia/Perth")
        self.assertEqual(start, datetime(2026, 3, 15, 10, 0, tzinfo=wa))
        self.assertEqual(end, datetime(2026, 3, 15, 14, 0, tzinfo=wa))

    def test_midnight_crossing_rolls_end_to_next_day(self):
        """When the end time is earlier in the day than the start time, one day is added."""
        start, end = parse_event_datetime("May 16, 2026 at 22:00 - 1am (NSW/ACT/VIC/TAS timezone)")
        nsw = ZoneInfo("Australia/Sydney")
        self.assertEqual(start, datetime(2026, 5, 16, 22, 0, tzinfo=nsw))
        self.assertEqual(end, datetime(2026, 5, 17, 1, 0, tzinfo=nsw))

    def test_unknown_state_falls_back_to_settings_timezone(self):
        with patch("underground_crm.management.commands.import_pages.settings") as mock_settings:
            mock_settings.TIME_ZONE = "UTC"
            start, _ = parse_event_datetime("January 1, 2026 at 10:00 - 2pm (ZZZ timezone)")
        self.assertEqual(start.utcoffset().total_seconds(), 0)

    def test_legacy_format_without_end_time_or_timezone(self):
        """Older pages give a weekday, day-first date and 12-hour start, with no end or timezone."""
        site_timezone = ZoneInfo(settings.TIME_ZONE)
        start, end = parse_event_datetime("Sunday 15 January, 2023 at  5:30pm")
        self.assertEqual(
            start,
            datetime(2023, 1, 15, 17, 30, tzinfo=site_timezone),
            msg="5:30pm on 15 January 2023, in the site's timezone since none was given",
        )
        self.assertIsNone(end, msg="The page stated no end time, so none should be invented")

    def test_end_time_without_timezone_label(self):
        site_timezone = ZoneInfo(settings.TIME_ZONE)
        start, end = parse_event_datetime("May 16, 2026 at 18:00 - 11pm")
        self.assertEqual(start, datetime(2026, 5, 16, 18, 0, tzinfo=site_timezone))
        self.assertEqual(end, datetime(2026, 5, 16, 23, 0, tzinfo=site_timezone))

    def test_timezone_label_without_end_time(self):
        qld = ZoneInfo("Australia/Brisbane")
        start, end = parse_event_datetime("July 4, 2026 at 14:00 (QLD timezone)")
        self.assertEqual(start, datetime(2026, 7, 4, 14, 0, tzinfo=qld))
        self.assertIsNone(end)

    def test_leading_whitespace_is_stripped(self):
        clean = parse_event_datetime("May 16, 2026 at 18:00 - 11pm (VIC timezone)")
        padded = parse_event_datetime("    May 16, 2026 at 18:00 - 11pm (VIC timezone)")
        self.assertEqual(clean, padded)


def encode_as_cloudflare(text: str, key: int = 0x5A) -> str:
    """The inverse of decode_cloudflare_protected_email."""
    return bytes([key, *(byte ^ key for byte in text.encode("utf-8"))]).hex()


class TestDecodeCloudflareProtectedEmail(unittest.TestCase):

    def test_decode(self):
        self.assertEqual(
            decode_cloudflare_protected_email(
                "dbb8b4b5afbab8af9bbdaea8b2b4b5abbaa9afa2f5b4a9bcf5baae"
            ),
            "contact@fusionparty.org.au",
        )

    def test_decode_unescapes_the_query_string_of_a_link(self):
        self.assertEqual(
            decode_cloudflare_protected_email(
                encode_as_cloudflare("a@example.org?subject=Hi&amp;body=Yo")
            ),
            "a@example.org?subject=Hi&body=Yo",
        )

    def test_decode_rejects_text_that_is_not_hexadecimal(self):
        self.assertIsNone(decode_cloudflare_protected_email("not-hex"))


class TestRestoreCloudflareProtectedEmailAddresses(unittest.TestCase):
    """The legacy pages were fetched through Cloudflare's Email Address
    Obfuscation, which replaced each address with "[email protected]"."""

    logger_name = "underground_crm.management.commands.import_pages"

    @staticmethod
    def hidden_address(href_text: str = "contact@example.org") -> str:
        return (
            f'<p><a href="/cdn-cgi/l/email-protection#{encode_as_cloudflare(href_text)}">'
            f'<span class="__cf_email__" data-cfemail="{encode_as_cloudflare("contact@example.org")}">'
            "[email&nbsp;protected]</span></a> 🙋</p>"
        )

    def restore(self, markup: str) -> BeautifulSoup:
        soup = BeautifulSoup(markup, "html.parser")
        restore_cloudflare_protected_email_addresses(soup, "page.html")
        return soup

    def test_hidden_address_becomes_a_link_to_the_decoded_address(self):
        soup = self.restore(self.hidden_address())
        link = soup.find("a")
        self.assertEqual(link["href"], "mailto:contact@example.org")
        self.assertEqual(link.get_text(), "contact@example.org")
        self.assertEqual(soup.get_text(), "contact@example.org 🙋")

    def test_query_string_of_the_link_is_kept(self):
        markup = self.hidden_address("contact@example.org?subject=hosting%20a%20sign&amp;body=Hi")
        link = self.restore(markup).find("a")
        self.assertEqual(
            link["href"], "mailto:contact@example.org?subject=hosting%20a%20sign&body=Hi"
        )
        self.assertEqual(link.get_text(), "contact@example.org")

    def test_text_of_a_hidden_link_is_kept(self):
        markup = f'<a href="/cdn-cgi/l/email-protection#{encode_as_cloudflare("contact@example.org")}">email us</a>'
        link = self.restore(markup).find("a")
        self.assertEqual(link["href"], "mailto:contact@example.org")
        self.assertEqual(link.get_text(), "email us")

    def test_hidden_address_outside_a_link_becomes_text(self):
        markup = f'<p>Write to <span data-cfemail="{encode_as_cloudflare("contact@example.org")}">[email protected]</span></p>'
        self.assertEqual(self.restore(markup).get_text(), "Write to contact@example.org")

    def test_link_without_an_encoded_address_is_kept_and_warned_of(self):
        markup = '<a href="/cdn-cgi/l/email-protection">[email\xa0protected]</a>'
        soup = BeautifulSoup(markup, "html.parser")
        with self.assertLogs(self.logger_name, level="WARNING") as logs:
            restore_cloudflare_protected_email_addresses(soup, "page.html")
        self.assertEqual(soup.find("a")["href"], "/cdn-cgi/l/email-protection")
        self.assertEqual(len(logs.output), 1)
        self.assertIn("page.html", logs.output[0])

    def test_ordinary_mailto_link_is_left_alone(self):
        markup = '<a href="mailto:contact@example.org">Email us</a>'
        soup = BeautifulSoup(markup, "html.parser")
        with self.assertNoLogs(self.logger_name, level="INFO"):
            restore_cloudflare_protected_email_addresses(soup, "page.html")
        self.assertEqual(str(soup), markup)


class EventPageBuildingTest(django.test.TestCase):
    event_html_file = Path(__file__).parent / "event_sample.html"

    def test_event_keeps_the_time_zone_that_its_legacy_page_names(self):
        event_soup, importable_html = extract_importable_html(
            self.event_html_file, importable_dir=None
        )
        page = build_event_page(
            document_soup=event_soup,
            importable_html=importable_html,
            attributes={"slug": "fundraising-dinner", "name": "Fundraising dinner"},
            slug="fundraising-dinner",
            site=Site.objects.first(),
        )
        legacy_start, _ = extract_event_time(event_soup)
        self.assertEqual(
            page.time_zone,
            legacy_start.tzinfo,
            msg="The editor must see the times as the legacy page gave them",
        )


class TestEventDetailExtraction(unittest.TestCase):
    event_html_file = Path(__file__).parent / "event_sample.html"

    @classmethod
    def setUpClass(cls):
        cls.event_soup, _ = extract_importable_html(cls.event_html_file, importable_dir=None)
        cls.assertTrue(cls, cls.event_soup)

    def test_get_event_detail_pairs(self):
        event_detail_pairs = get_event_detail_pairs(self.event_soup)
        self.assertTrue(event_detail_pairs)
        self.assertGreaterEqual(len(event_detail_pairs), 4)

    def test_extract_host_parts(self):
        host_attributes = extract_host_attributes(self.event_soup)
        self.assertTrue(host_attributes)
        self.assertIsInstance(host_attributes, list)
        self.assertEqual(
            len(host_attributes),
            2,
            msg="A host name and email address were expected for this sample",
        )
        self.assertIsNone(
            get_host_by_email_address(host_attributes[0]),
            msg="The first attribute was expected to be a name, not an email address",
        )
        self.assertTrue(host_attributes[0].strip())

    def test_extract_event_time(self):
        start, end = extract_event_time(self.event_soup)
        self.assertTrue(start)
        self.assertTrue(end)
        self.assertIsInstance(start, datetime)
        self.assertIsInstance(end, datetime)
        self.assertLess(start, end)
        self.assertEqual(
            start, datetime(2026, 5, 16, 18, 0, 0, 0, tzinfo=ZoneInfo("Australia/Sydney"))
        )
        self.assertEqual(
            end, datetime(2026, 5, 16, 23, 0, 0, 0, tzinfo=ZoneInfo("Australia/Sydney"))
        )

    def test_extract_event_population(self):
        population = extract_event_population(self.event_soup)
        self.assertEqual(
            8, population, msg="The sample event had 8 people who had RSVP'd as coming"
        )

    def test_extract_event_venue(self):
        venue = extract_event_venue(self.event_soup, create_if_not_found=False)
        self.assertTrue(venue)
        self.assertEqual(venue.country_code, "AU")
        self.assertEqual(venue.city, "Brunswick")
        self.assertEqual(venue.postcode, "3056")
        self.assertEqual(venue.line1, "Hanging Gardens of Brunswick")
        self.assertEqual(venue.line2, "Unit 701")
        self.assertEqual(venue.line3, "5 Ovens Street")


class TestBlogExtraction(unittest.TestCase):
    blog_html_file = Path(__file__).parent / "blog_sample.html"

    @classmethod
    def setUpClass(cls):
        cls.blog_soup, _ = extract_importable_html(cls.blog_html_file, importable_dir=None)
        cls.assertTrue(cls, cls.blog_soup)

    def test_extract_page_size(self):
        page_size = extract_page_size(self.blog_soup)
        self.assertEqual(10, page_size)


class TestDonationExtraction(unittest.TestCase):
    donate_html_file = Path(__file__).parent / "donate_sample.html"

    @classmethod
    def setUpClass(cls):
        cls.donate_soup, _ = extract_importable_html(cls.donate_html_file, importable_dir=None)
        cls.assertTrue(cls, cls.donate_soup)

    def test_monthly_payments_allowed(self):
        allow_monthly, _ = extract_donation_frequency(self.donate_soup)
        self.assertTrue(allow_monthly, "Monthly radio button was present on the donate page")

    def test_annual_payments_not_offered(self):
        _, allow_annual = extract_donation_frequency(self.donate_soup)
        self.assertFalse(allow_annual, "No annual radio button was present on the donate page")

    def test_frequency_when_only_one_time_present(self):
        html = """
        <fieldset>
          <legend>Donation frequency</legend>
          <input type="radio" value="one-time"/>
        </fieldset>
        """
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        allow_monthly, allow_annual = extract_donation_frequency(soup)
        self.assertFalse(allow_monthly)
        self.assertFalse(allow_annual)

    def test_frequency_when_all_three_present(self):
        html = """
        <fieldset>
          <legend>Donation frequency</legend>
          <input type="radio" value="one-time"/>
          <input type="radio" value="monthly"/>
          <input type="radio" value="annual"/>
        </fieldset>
        """
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        allow_monthly, allow_annual = extract_donation_frequency(soup)
        self.assertTrue(allow_monthly)
        self.assertTrue(allow_annual)

    def test_frequency_yearly_alias_counts_as_annual(self):
        html = """
        <fieldset>
          <legend>Donation frequency</legend>
          <input type="radio" value="one-time"/>
          <input type="radio" value="monthly"/>
          <input type="radio" value="yearly"/>
        </fieldset>
        """
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        _, allow_annual = extract_donation_frequency(soup)
        self.assertTrue(allow_annual)

    def test_frequency_returns_false_false_when_no_frequency_fieldset(self):
        html = "<div><input type='radio' value='monthly'/></div>"
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        self.assertEqual(extract_donation_frequency(soup), (False, False))


class TestVolunteerSignupExtraction(unittest.TestCase):
    """
    volunteer_sample.html is a real fetched copy of fusionparty.org.au's
    "Volunteer Signup" page (legacy page id 3358). The fetched snapshot
    reflects one already-signed-up member's current answers (e.g. "Blog
    writer" is checked) — extract_form_inputs() must ignore that state and
    only pull out the field descriptions, not that member's answers.
    """

    volunteer_html_file = Path(__file__).parent / "volunteer_sample.html"
    expected_checkbox_count = 17
    # The <label> of one of volunteer_sample.html's checkboxes.
    doorknocking_question = "Doorknocking"

    @classmethod
    def setUpClass(cls):
        cls.volunteer_soup, _ = extract_importable_html(
            cls.volunteer_html_file, importable_dir=None
        )
        cls.form_tag = cls.volunteer_soup.find(id="content").find("form")
        cls.assertTrue(cls, cls.form_tag)

    def test_extracts_one_entry_per_checkbox_plus_two_free_text_fields(self):
        inputs = extract_form_inputs(self.form_tag)
        checkbox_count = sum(1 for i in inputs if i.input_type == "checkbox")
        text_count = sum(1 for i in inputs if i.input_type == "text")
        self.assertEqual(
            checkbox_count,
            self.expected_checkbox_count,
            msg="The sample page has one checkbox per volunteer_type_ids[] option",
        )
        self.assertEqual(
            text_count,
            2,
            msg="The sample page has one text input (availability) and one textarea (comments)",
        )

    def test_extracts_expected_checkbox_label(self):
        inputs = extract_form_inputs(self.form_tag)
        descriptions = [i.description for i in inputs]
        self.assertIn("Party engagement (calling members)", descriptions)

    def test_extracts_expected_text_field_labels(self):
        inputs = extract_form_inputs(self.form_tag)
        descriptions = [i.description for i in inputs]
        self.assertIn("When are you available? (optional)", descriptions)
        self.assertIn("Comments, other ideas, etc. (optional)", descriptions)

    def test_hidden_bookkeeping_fields_are_excluded(self):
        descriptions = [i.description for i in extract_form_inputs(self.form_tag)]
        # authenticity_token, page_id, return_to, activity_is_private, and the
        # Rails-style empty-array fallback are all type="hidden" — none of them
        # are real questions.
        self.assertNotIn("authenticity_token", descriptions)
        self.assertNotIn("page_id", descriptions)

    def test_honeypot_email_code_field_is_excluded(self):
        """
        The "Optional email code" field is wrapped in a div with
        aria-hidden="true" and style="display:none" — it's used to recognise
        an already-logged-in visitor via a code, not a real question.
        """
        descriptions = [i.description for i in extract_form_inputs(self.form_tag)]
        self.assertNotIn("Optional email code", descriptions)


class TestLegacyPlaceholderExtraction(unittest.TestCase):
    """A legacy text input's placeholder attribute carries over to the input
    block it becomes, while a checkbox (which has no placeholder) starts
    unticked."""

    suburb_question = "Which suburb do you live in?"
    suburb_placeholder = "e.g. Brunswick"
    updates_question = "Send me campaign updates"

    def setUp(self):
        form_html = f"""
            <form>
              <label for="signup_suburb">{self.suburb_question}</label>
              <input type="text" id="signup_suburb" name="signup[suburb]"
                     placeholder="{self.suburb_placeholder}">
              <input type="checkbox" id="signup_updates" name="signup[updates]">
              <label for="signup_updates">{self.updates_question}</label>
            </form>
        """
        self.form_tag = BeautifulSoup(form_html, "html.parser").find("form")

    def test_placeholder_becomes_the_input_blocks_placeholder(self):
        suburb, updates = extract_form_inputs(self.form_tag)
        self.assertEqual(
            form_input_block_value(suburb),
            {
                "label": self.suburb_question,
                "help_text": "",
                "required": False,
                "placeholder": self.suburb_placeholder,
            },
        )
        self.assertEqual(
            form_input_block_value(updates),
            {"label": self.updates_question, "help_text": "", "required": False, "default": False},
        )


class TestBuildVolunteerSignupPage(django.test.TestCase):
    volunteer_html_file = Path(__file__).parent / "volunteer_sample.html"
    expected_checkbox_count = 17
    # The <label> of one of volunteer_sample.html's checkboxes.
    doorknocking_question = "Doorknocking"

    def setUp(self):
        self.document_soup, self.importable_html = extract_importable_html(
            self.volunteer_html_file, importable_dir=None
        )
        self.attributes = {
            "slug": "volunteer",
            "name": "Volunteer",
            "headline": "Become a volunteer",
            "title": "Volunteer - Fusion Party",
            "excerpt": "Fusion is staffed entirely by volunteers.",
            "page_type_name": "Volunteer Signup",
            "published_at": "2024-07-29T08:49:30+10:00",
        }
        self.site = Site.objects.first()

    def _build_and_save(self) -> FormPage:
        page = build_form_page(
            document_soup=self.document_soup,
            importable_html=self.importable_html,
            attributes=self.attributes,
            slug="volunteer",
            site=self.site,
        )
        Page.objects.get(id=1).add_child(instance=page)
        page.save()
        page.refresh_from_db()
        return page

    def test_creates_an_input_block_per_checkbox_and_free_text_field(self):
        page = self._build_and_save()

        self.assertEqual(
            len(page.inputs),
            self.expected_checkbox_count + 2,
            msg="Every checkbox plus the availability and comments fields should become an input block",
        )
        labels = [block.value["label"] for block in page.inputs]
        self.assertIn(
            self.doorknocking_question,
            labels,
            msg="Each legacy question's text should become the label of its input block",
        )
        question_html = " ".join(
            block.value for block in list(page.body) if block.block_type == "html"
        )
        self.assertNotIn(
            self.doorknocking_question,
            question_html,
            msg="The question is the input's label now, so it must not also be repeated as page content",
        )

    def test_form_html_is_removed_from_the_html_block(self):
        page = self._build_and_save()
        html_blocks = [block.value for block in page.body if block.block_type == "html"]
        self.assertTrue(html_blocks, msg="The intro copy ahead of the form should still be kept")
        combined_html = " ".join(html_blocks)
        self.assertNotIn(
            "<form",
            combined_html,
            msg="The raw <form> markup must not be duplicated alongside the input blocks",
        )

    def test_reimporting_builds_the_same_input_blocks(self):
        """A --replace re-import must extract the same set of inputs each time."""
        first_page = self._build_and_save()

        second_page = build_form_page(
            document_soup=self.document_soup,
            importable_html=self.importable_html,
            attributes=self.attributes,
            slug="volunteer-2",
            site=self.site,
        )
        Page.objects.get(id=1).add_child(instance=second_page)
        second_page.save()
        second_page.refresh_from_db()

        self.assertEqual(
            [(block.block_type, block.value["label"]) for block in first_page.inputs],
            [(block.block_type, block.value["label"]) for block in second_page.inputs],
            msg="Re-running the importer against the same source page must extract identical inputs",
        )

    def test_volunteer_signup_page_applies_the_volunteer_tag(self):
        volunteer_tag_name = "Volunteer"
        page = self._build_and_save()
        tag_names = set(page.tags_to_apply.values_list("name", flat=True))
        self.assertEqual(
            tag_names,
            {volunteer_tag_name},
            msg=(
                "A 'Volunteer Signup' page should tag authenticated submitters as "
                f"'{volunteer_tag_name}' via tags_to_apply"
            ),
        )


class TestBuildSignupPage(django.test.TestCase):
    """
    signup_sample.html models the legacy "Signup" page type: a <form> whose
    fields address the visitor's own record. build_registration_page() must
    turn it into a RegistrationPage of person_field blocks — mapping legacy
    field names onto whitelisted Person fields, keeping the legacy question
    text as each block's label, and dropping identity fields (which
    RegistrationForm renders by itself) plus anything unmappable.
    """

    signup_html_file = Path(__file__).parent / "signup_sample.html"

    def setUp(self):
        self.document_soup, self.importable_html = extract_importable_html(
            self.signup_html_file, importable_dir=None
        )
        self.attributes = {
            "slug": "join",
            "name": "Join",
            "headline": "Join Fusion and make a difference!",
            "title": "Join Fusion and make a difference!",
            "excerpt": "Fusion is dedicated to thinking of long-term solutions.",
            "page_type_name": "Signup",
            "published_at": "2017-04-09T07:30:00+10:00",
        }
        self.site = Site.objects.first()

    def _build_and_save(self) -> RegistrationPage:
        page = build_registration_page(
            document_soup=self.document_soup,
            importable_html=self.importable_html,
            attributes=self.attributes,
            slug="join",
            site=self.site,
        )
        Page.objects.get(id=1).add_child(instance=page)
        page.save()
        page.refresh_from_db()
        return page

    def test_signup_page_type_maps_to_registration_page(self):
        self.assertIs(PAGE_BUILDING_MAP["Signup"], build_registration_page)

    def test_whitelisted_fields_become_person_field_blocks_with_legacy_labels(self):
        page = self._build_and_save()
        blocks_by_person_field = {
            block.value["field"]: block.value["label_override"] for block in page.inputs
        }
        self.assertEqual(
            blocks_by_person_field,
            {
                "mobile_number": "Mobile phone",
                "home_address": "Address",
                "email_opt_in": "Send me email updates",
            },
            msg=(
                "Each legacy signup field whose name matches a whitelisted Person "
                "field should become a person_field block labelled with the legacy "
                "question text; the legacy submitted_address question maps to the "
                "home-address role; identity fields (first/last name, email) are "
                "rendered by RegistrationForm itself, and the employer field has "
                "no Person counterpart to write to"
            ),
        )

    def test_intro_copy_is_kept_without_the_form_markup(self):
        page = self._build_and_save()
        html_blocks = [block.value for block in page.body if block.block_type == "html"]
        combined_html = " ".join(html_blocks)
        self.assertIn(
            "long-term solutions",
            combined_html,
            msg="The intro copy ahead of the form should still be kept",
        )
        self.assertNotIn(
            "<form",
            combined_html,
            msg="The raw <form> markup must not be duplicated alongside the person_field blocks",
        )


class TestBuildFormPageTagging(django.test.TestCase):
    """
    "Feedback" and "Suggestion Box" share build_form_page's <form>-extraction
    logic with "Volunteer Signup", but submitting them says nothing about
    whether the submitter volunteers, so they must not pick up the
    "Volunteer" tag.
    """

    feedback_html_file = Path(__file__).parent / "volunteer_sample.html"

    def setUp(self):
        self.document_soup, self.importable_html = extract_importable_html(
            self.feedback_html_file, importable_dir=None
        )
        self.site = Site.objects.first()

    def _build_and_save(self, page_type_name: str, slug: str) -> FormPage:
        attributes = {
            "slug": slug,
            "name": page_type_name,
            "headline": page_type_name,
            "title": f"{page_type_name} - Fusion Party",
            "page_type_name": page_type_name,
            "published_at": "2024-07-29T08:49:30+10:00",
        }
        page = build_form_page(
            document_soup=self.document_soup,
            importable_html=self.importable_html,
            attributes=attributes,
            slug=slug,
            site=self.site,
        )
        Page.objects.get(id=1).add_child(instance=page)
        page.save()
        page.refresh_from_db()
        return page

    def test_feedback_page_has_no_tags_to_apply(self):
        page = self._build_and_save("Feedback", slug="feedback")
        self.assertFalse(
            page.tags_to_apply.exists(),
            msg="A 'Feedback' submission doesn't indicate the submitter is a volunteer",
        )

    def test_suggestion_box_page_has_no_tags_to_apply(self):
        page = self._build_and_save("Suggestion Box", slug="suggestion-box")
        self.assertFalse(
            page.tags_to_apply.exists(),
            msg="A 'Suggestion Box' submission doesn't indicate the submitter is a volunteer",
        )


class TestIsSiteRoot(unittest.TestCase):
    def test_url_path_slash_is_the_site_root(self):
        self.assertTrue(is_site_root({"url_path": "/"}))

    def test_other_url_paths_are_not_the_site_root(self):
        self.assertFalse(is_site_root({"url_path": "/some-page"}))

    def test_missing_url_path_is_not_the_site_root(self):
        self.assertFalse(is_site_root({}))


@django.test.override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
)
class TestReplaceRootPage(django.test.TestCase):
    """
    A legacy page whose own url_path was "/" must become the site's root
    (home) page in place of whatever page is there already, rather than
    being imported underneath it — see Command._replace_root_page().

    Uses a local-memory cache instead of the project's configured (Redis)
    cache: moving a page fires Wagtail's post_page_move signal, which reads
    through the default cache to resolve site root paths, and that lookup
    shouldn't require a real cache backend to be running for this test.
    """

    def setUp(self):
        self.site = Site.objects.first()
        self.old_root = self.site.root_page.specific
        self.child = UndergroundBasicPage(title="Existing subpage", slug="existing-subpage")
        self.old_root.add_child(instance=self.child)

    def test_new_page_becomes_the_site_root(self):
        new_page = UndergroundBasicPage(title="home4", slug="home4")
        updated = Command()._replace_root_page(self.site, self.old_root, new_page)

        self.site.refresh_from_db()
        self.assertEqual(self.site.root_page_id, updated.pk)

    def test_existing_subpages_stay_in_place_under_the_new_root(self):
        new_page = UndergroundBasicPage(title="home4", slug="home4")
        updated = Command()._replace_root_page(self.site, self.old_root, new_page)

        self.child.refresh_from_db()
        self.assertEqual(self.child.get_parent().pk, updated.pk)

    def test_old_root_page_no_longer_exists(self):
        old_root_pk = self.old_root.pk
        new_page = UndergroundBasicPage(title="home4", slug="home4")
        Command()._replace_root_page(self.site, self.old_root, new_page)

        self.assertFalse(Page.objects.filter(pk=old_root_pk).exists())


@django.test.override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
)
class TestRootPageValidation(django.test.TestCase):
    """
    A Site's root_page must point at an ordinary page beneath Wagtail's own
    internal tree root, never at that tree root itself — the tree root has
    no parent, and treebeard's own add_child()/move() calls in
    _replace_root_page() assume the page they're operating on does. A
    misconfigured Site (root_page pointing at the tree root) used to surface
    as a bare `AttributeError: 'NoneType' object has no attribute
    'add_child'`; this checks the command instead raises a clear,
    actionable CommandError before doing any work.

    Uses a local-memory cache instead of the project's configured (Redis)
    cache, same as TestReplaceRootPage above: creating a Site fires
    Wagtail's post_save signal handler, which clears a site-root-paths cache
    entry, and that shouldn't require a real cache backend to be running.
    """

    def test_site_root_page_with_no_parent_raises_a_clear_error(self):
        tree_root = Page.objects.get(id=1)
        misconfigured_site = Site.objects.create(
            hostname="misconfigured.example.com",
            root_page=tree_root,
        )
        with tempfile.TemporaryDirectory() as domain_dir:
            with self.assertRaises(CommandError) as context:
                Command().create_pages_from_path(
                    domain_dir=Path(domain_dir),
                    should_replace=False,
                    page_building_map=PAGE_BUILDING_MAP,
                    site=misconfigured_site,
                    slug=None,
                )
        self.assertIn(
            "has no parent",
            str(context.exception),
            msg=(
                "The error should name the actual misconfiguration (the site's "
                "root page has no parent) instead of surfacing treebeard's own "
                "AttributeError from deep inside _replace_root_page()"
            ),
        )


class TestFormPageTypeMapping(unittest.TestCase):
    """
    "Volunteer Signup", "Feedback", and "Suggestion Box" are all legacy page
    types backed by a plain <form>, so they must all be routed to the same
    FormPage builder rather than being skipped as unsupported.
    """

    form_backed_legacy_types = ["Volunteer Signup", "Feedback", "Suggestion Box"]

    def test_form_backed_legacy_types_map_to_build_form_page(self):
        for legacy_type in self.form_backed_legacy_types:
            with self.subTest(legacy_type=legacy_type):
                self.assertEqual(
                    PAGE_BUILDING_MAP.get(legacy_type),
                    build_form_page,
                    msg=f"'{legacy_type}' is a form-only legacy page type and should build a FormPage",
                )


class TestImportedPagesArePublished(django.test.TestCase):
    """
    add_child() saves a page's row and nothing else, so an imported page used
    to be live yet have no revision: no history in the admin, no live
    revision, and no first_published_at — which is the date feeds list and
    order a post by. The import must publish what it creates, dating the
    publication to when the legacy page was published rather than to the
    import.

    Uses a local-memory cache for the same reason as TestReplaceRootPage:
    saving a page under a Site reads the site-root-paths cache.
    """

    LEGACY_PUBLICATION_DATE = "2019-03-14T09:30:00+11:00"
    PAGE_SLUG = "our-values"
    NEWS_SLUG = "news"
    PAGE_HTML = (
        "<html><head><title>Our values</title>"
        '<meta property="og:image" content="https://example.org/values.jpg">'
        '<meta property="og:type" content="article">'
        '<meta property="og:description" content="What we stand for.">'
        "</head><body>"
        '<div id="content"><p>We are committed to evidence-based policy.</p></div>'
        "</body></html>"
    )
    # A legacy blog lists its posts in a <ul>, from which the feed's page size is read.
    NEWS_HTML = PAGE_HTML.replace(
        "<p>We are committed to evidence-based policy.</p>",
        "<ul><li>Our values</li><li>Our first year</li></ul>",
    )

    def _write_legacy_page(
        self, domain_dir: Path, slug: str, page_type_name: str, html: str = PAGE_HTML, **attributes
    ):
        (domain_dir / f"{slug}.html").write_text(html, encoding="utf-8")
        record = {
            "id": 1,
            "attributes": {"page_type_name": page_type_name, "title": "Our values", **attributes},
        }
        (domain_dir / f"{slug}.json").write_text(json.dumps(record), encoding="utf-8")

    def _import(self, domain_dir: Path, slug: str):
        Command().create_pages_from_path(
            domain_dir=domain_dir,
            should_replace=False,
            page_building_map=PAGE_BUILDING_MAP,
            site=Site.objects.first(),
            slug=slug,
        )
        return Page.objects.get(slug=slug)

    def test_imported_page_has_a_live_revision_and_its_legacy_publication_date(self):
        with tempfile.TemporaryDirectory() as domain_dir:
            self._write_legacy_page(
                Path(domain_dir),
                self.PAGE_SLUG,
                "Basic",
                published_at=self.LEGACY_PUBLICATION_DATE,
            )
            page = self._import(Path(domain_dir), self.PAGE_SLUG)

        self.assertTrue(page.live, msg="An imported page should be visible on the site")
        self.assertIsNotNone(
            page.live_revision,
            msg="Publishing creates the revision that the admin's history and 'live' status refer to",
        )
        self.assertFalse(
            page.has_unpublished_changes,
            msg="The live revision is the page as imported, so there is nothing unpublished",
        )
        self.assertEqual(
            page.first_published_at,
            datetime.fromisoformat(self.LEGACY_PUBLICATION_DATE),
            msg="Feeds date a post by first_published_at, which should be when the legacy page was published",
        )

    def test_images_are_internalized_when_an_image_resolver_is_given(self):
        image_id = 42
        html = self.PAGE_HTML.replace(
            "<p>We are committed",
            '<p><img src="/uploads/values.png" alt="Values"></p><p>We are committed',
        )
        requested = []

        def resolver(source, alt):
            requested.append((source, alt))
            return image_id

        with tempfile.TemporaryDirectory() as domain_dir:
            self._write_legacy_page(Path(domain_dir), self.PAGE_SLUG, "Basic", html=html)
            Command().create_pages_from_path(
                domain_dir=Path(domain_dir),
                should_replace=False,
                page_building_map=PAGE_BUILDING_MAP,
                site=Site.objects.first(),
                slug=self.PAGE_SLUG,
                image_resolver=resolver,
            )
        page = Page.objects.get(slug=self.PAGE_SLUG).specific

        self.assertEqual(requested, [("/uploads/values.png", "Values")])
        image_blocks = [b for b in page.body.get_prep_value() if b["type"] == IMAGE_BLOCK]
        self.assertEqual([b["value"]["image"] for b in image_blocks], [image_id])

    def test_no_image_internalization_option_gives_no_resolver(self):
        self.assertIsNone(Command().build_image_resolver({"no_image_internalization": True}))
        self.assertIsNotNone(Command().build_image_resolver({}))

    def test_page_imported_under_a_parent_slug_is_published_too(self):
        with tempfile.TemporaryDirectory() as domain_dir:
            self._write_legacy_page(Path(domain_dir), self.NEWS_SLUG, "Blog", html=self.NEWS_HTML)
            self._import(Path(domain_dir), self.NEWS_SLUG)
            self._write_legacy_page(
                Path(domain_dir),
                self.PAGE_SLUG,
                "Blog Post",
                parent_slug=self.NEWS_SLUG,
                published_at=self.LEGACY_PUBLICATION_DATE,
            )
            post = self._import(Path(domain_dir), self.PAGE_SLUG)

        self.assertEqual(post.get_parent().slug, self.NEWS_SLUG)
        self.assertIsNotNone(
            post.live_revision, msg="A post nested under a feed should be published as well"
        )


# Tests for how import_pages builds a FeedPage's fallback section from a legacy
# Blog or Calendar page that has a section headed "Previous …" or "Past …".
#
# The HTML mirrors the legacy pages that were fetched for the migration: the
# Candidates blog ends its list with a "Previous Candidates" section beside the
# list, and the Events calendar keeps its "Previous Events" section inside a
# ``div#intro``.

CANDIDATES_LEGACY_ID = "4215"
CANDIDATES_SLUG = "candidates"
CANDIDATE_NAMES = [
    "Margaret Thompson",
    "Bob Smith",
    "Susan Clarke",
    "David Walker",
    "Helen Fraser",
    "Peter Morrison",
    "Janet Hughes",
    "Michael Bennett",
    "Karen Wilson",
    "Andrew Campbell",
    "Elizabeth Turner",
    "Richard Doyle",
]
# More or fewer candidates than the default page size, to show that the page
# size follows the length of the list in either case.
LISTED_CANDIDATES = random.sample(CANDIDATE_NAMES, k=random.randint(1, len(CANDIDATE_NAMES)))

PREVIOUS_CANDIDATES_HEADING = "Previous Candidates"
PREVIOUS_CANDIDATES_TEXT = "You can see our history of candidates for past elections here."
FIND_YOUR_CANDIDATES_TEXT = (
    "Visit the Australian Electoral Commission website to check your electorate."
)

EVENTS_SLUG = "events"
CALENDAR_INTRODUCTION = "Keep us close and plan ahead by adding our calendar."
PAST_EVENTS_HEADING = "Past Events"
PAST_EVENT_TITLES = random.sample(
    [
        "Annual General Meeting, 23rd October 2022",
        "Monthly Members' Meeting, 30th November 2022",
        "NSW Candidates Forum, 4th May 2022",
        "National Campaign Launch, 26th March 2022",
    ],
    k=2,
)


def page_html(content: str, title: str) -> str:
    """A whole legacy page, with the ``<head>`` that get_page_args reads."""
    return f"""<!DOCTYPE html>
<html>
<head>
  <title>{title} - Fusion Party</title>
  <meta property="og:image" content="https://example.org/share.png">
  <meta property="og:type" content="website">
  <meta property="og:description" content="{title} of the Fusion Party">
</head>
<body>
  <main id="content">
    <div id="content">{content}</div>
  </main>
</body>
</html>"""


def candidate_list_item(name: str) -> str:
    slug = name.lower().replace(" ", "_")
    return f"""
      <li id="blog-post-page-{slug}">
        <header><h3><a href="/{slug}" class="text-reset">{name} for the Senate</a></h3></header>
      </li>"""


def pagination_html(slug: str, last_page_number: int) -> str:
    """The legacy listing's ``<ul class="pagination">``, as shown on its first page."""
    numbered = "".join(
        f'<li class="page-item"><a class="page-link" href="https://www.fusionparty.org.au/{slug}?page={number}">{number}</a></li>'
        for number in range(2, last_page_number + 1)
    )
    return f"""
    <nav><ul class="pagination">
      <li class="page-item active"><a class="page-link" href="#">1</a></li>{numbered}
    </ul></nav>"""


def candidates_page_html(
    names: list[str], fallback_heading: str = PREVIOUS_CANDIDATES_HEADING, pagination: str = ""
) -> str:
    items = "".join(candidate_list_item(name) for name in names)
    return page_html(
        f"""
      <h2>Find Your Candidates</h2>
      <p>{FIND_YOUR_CANDIDATES_TEXT}</p>
      <div class="isogrid">
        <ul class="list-unstyled mb-4" id="blog-page-{CANDIDATES_LEGACY_ID}">{items}</ul>
      </div>
      {pagination}
      <h2 class="h-underline h-pink">{fallback_heading}</h2>
      <p>{PREVIOUS_CANDIDATES_TEXT}</p>""",
        title="Candidates",
    )


def events_page_html() -> str:
    past_events = "".join(f"<p>{title}</p>" for title in PAST_EVENT_TITLES)
    return page_html(
        f"""
      <p>{CALENDAR_INTRODUCTION}</p>
      No events yet.
      <div class="intro" id="intro">
        <h2 class="h-underline h-purple">{PAST_EVENTS_HEADING}</h2>
        {past_events}
      </div>""",
        title="Events",
    )


def build_candidates_page(html: str) -> FeedPage:
    return build_feed_page(
        document_soup=BeautifulSoup(html, "html.parser"),
        importable_html=html,
        attributes={"id": CANDIDATES_LEGACY_ID, "name": "Candidates"},
        slug=CANDIDATES_SLUG,
        site=None,
    )


def get_stream_text(stream_json: str) -> str:
    """The text of every rich text block in a StreamField's JSON."""
    return " ".join(
        BeautifulSoup(block["value"], "html.parser").get_text(" ")
        for block in json.loads(stream_json)
        if block["type"] == RICH_TEXT_BLOCK
    )


def get_stream_json(stream_value) -> str:
    """The JSON that a StreamField would save for `stream_value`."""
    return json.dumps(stream_value.get_prep_value())


class FallbackHeadingTest(SimpleTestCase):
    def test_a_heading_beginning_with_each_prefix_is_a_fallback_heading(self):
        for prefix in FALLBACK_HEADING_PREFIXES:
            heading_text = f"{prefix.strip().title()} Candidates"
            with self.subTest(heading_text=heading_text):
                heading = BeautifulSoup(f"<h2>{heading_text}</h2>", "html.parser").h2
                self.assertTrue(is_fallback_heading(heading))

    def test_markup_within_the_heading_is_ignored(self):
        heading = BeautifulSoup(
            "<h2><span>Previous</span>\n  <em>Events</em></h2>", "html.parser"
        ).h2
        self.assertTrue(
            is_fallback_heading(heading),
            "The words of the heading are split across elements and lines, which should "
            "be read as the one phrase that a visitor sees.",
        )

    def test_a_word_merely_beginning_with_a_prefix_is_not_a_fallback_heading(self):
        heading = BeautifulSoup("<h2>Previously on the campaign trail</h2>", "html.parser").h2
        self.assertFalse(
            is_fallback_heading(heading),
            "Each prefix ends with a space, so that only the whole word counts.",
        )


class BlogFallbackSectionTest(VerifiedCommentMixin, django.test.TestCase):
    def setUp(self):
        self.page = build_candidates_page(candidates_page_html(LISTED_CANDIDATES))

    def test_the_section_from_the_heading_onwards_becomes_the_fallback_section(self):
        fallback_text = get_stream_text(get_stream_json(self.page.fallback_section))
        self.assertIn(PREVIOUS_CANDIDATES_HEADING, fallback_text)
        self.assertIn(PREVIOUS_CANDIDATES_TEXT, fallback_text)
        self.assertNotIn(FIND_YOUR_CANDIDATES_TEXT, fallback_text)

    def test_the_body_no_longer_holds_the_fallback_section(self):
        body_text = get_stream_text(get_stream_json(self.page.body))
        self.assertIn(FIND_YOUR_CANDIDATES_TEXT, body_text)
        self.assertNotIn(PREVIOUS_CANDIDATES_HEADING, body_text)
        self.assertNotIn(PREVIOUS_CANDIDATES_TEXT, body_text)

    def test_the_listing_has_no_next_page_and_displays_its_fallback_section(self):
        self.assert_docstring_claim_has_checkmark(
            documented=get_page_size_without_next_page,
            name="get_page_size_without_next_page",
            stems=("equal", "next page"),
        )
        listed_count = len(LISTED_CANDIDATES)
        pages = Paginator(range(listed_count), self.page.page_size)
        self.assertEqual(pages.num_pages, 1, "Every listed candidate should be on the first page.")
        self.assertTrue(self.page.should_display_fallback(listed_count))
        self.assertFalse(
            self.page.should_display_fallback(self.page.page_size),
            "A full first page hides the fallback section, which is why the page size "
            "must exceed the number of listed items.",
        )

    def test_a_page_without_a_fallback_heading_keeps_its_section_in_the_body(self):
        page = build_candidates_page(
            candidates_page_html(LISTED_CANDIDATES, fallback_heading="Our Candidates' Record")
        )
        self.assertFalse(page.fallback_section)
        self.assertIn(PREVIOUS_CANDIDATES_TEXT, get_stream_text(get_stream_json(page.body)))
        self.assertEqual(page.page_size, len(LISTED_CANDIDATES))

    def test_a_listing_continuing_onto_further_pages_is_reported(self):
        last_page_number = random.randint(2, 7)
        with self.assertLogs(
            "underground_crm.management.commands.import_pages", level="WARNING"
        ) as logs:
            build_candidates_page(
                candidates_page_html(
                    LISTED_CANDIDATES,
                    pagination=pagination_html(CANDIDATES_SLUG, last_page_number),
                )
            )
        self.assertTrue(
            any("[fallback]" in message and CANDIDATES_SLUG in message for message in logs.output),
            logs.output,
        )


class CalendarFallbackSectionTest(VerifiedCommentMixin, django.test.TestCase):
    def setUp(self):
        html = events_page_html()
        self.page = build_feed_page(
            document_soup=BeautifulSoup(html, "html.parser"),
            importable_html=html,
            attributes={"id": "3453", "name": "Events"},
            slug=EVENTS_SLUG,
            site=None,
            ordering=FeedPage.Ordering.SOONEST_FIRST,
        )

    def test_the_section_within_the_intro_becomes_the_fallback_section(self):
        fallback_text = get_stream_text(get_stream_json(self.page.fallback_section))
        self.assertIn(PAST_EVENTS_HEADING, fallback_text)
        for title in PAST_EVENT_TITLES:
            self.assertIn(title, fallback_text)
        body_text = get_stream_text(get_stream_json(self.page.body))
        self.assertIn(CALENDAR_INTRODUCTION, body_text)
        self.assertNotIn(PAST_EVENTS_HEADING, body_text)

    def test_an_empty_calendar_gets_the_default_page_size(self):
        self.assert_docstring_claim_has_checkmark(
            documented=get_page_size_without_next_page,
            name="get_page_size_without_next_page",
            stems=("never below", "DEFAULT_PAGE_SIZE"),
        )
        self.assertEqual(
            self.page.page_size,
            DEFAULT_PAGE_SIZE,
            "The legacy calendar lists no events, so one more than its item count is "
            "below the default page size.",
        )
