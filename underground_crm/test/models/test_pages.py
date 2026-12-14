"""
Tests for PageWithMetadataForm: only staff with HTML permission may save a page
that holds Raw HTML in any of its StreamFields.
"""

import django.test
from wagtail.models import Site
from wagtail.test.utils.form_data import (
    inline_formset,
    nested_form_data,
    rich_text,
    streamfield,
)

from underground_crm.models import Person
from underground_crm.models.pages import FeedPage

RAW_HTML_BLOCK = ("html", "<iframe src='https://example.com/'></iframe>")
RICH_TEXT_BLOCK = ("rich_text", rich_text("<p>Previous events</p>"))


class RawHtmlPermissionTest(django.test.TestCase):
    def setUp(self) -> None:
        self.feed_page = FeedPage(title="Events", slug="events")
        Site.objects.get(is_default_site=True).root_page.add_child(instance=self.feed_page)
        self.form_class = FeedPage.edit_handler.bind_to_model(FeedPage).get_form_class()
        self.editor = Person.objects.create_user(email="editor@example.com", password="pw")

    def form(self, **stream_fields: list[tuple[str, str]]):
        streams = {"body": [], "fallback_section": []}
        streams.update(stream_fields)
        data = nested_form_data(
            {
                "title": "Events",
                "slug": "events",
                "page_size": "10",
                "ordering": FeedPage.Ordering.SOONEST_FIRST,
                "subscriptions": inline_formset([]),
                **{name: streamfield(blocks) for name, blocks in streams.items()},
            }
        )
        return self.form_class(
            data,
            instance=self.feed_page,
            for_user=self.editor,
            parent_page=self.feed_page.get_parent(),
        )

    def test_raw_html_in_each_stream_field_needs_permission(self) -> None:
        for field_name in ("body", "fallback_section"):
            with self.subTest(field_name=field_name):
                form = self.form(**{field_name: [RAW_HTML_BLOCK]})

                self.assertFalse(form.is_valid())
                self.assertIn(field_name, form.errors)

    def test_each_field_holding_raw_html_is_reported(self) -> None:
        form = self.form(body=[RAW_HTML_BLOCK], fallback_section=[RAW_HTML_BLOCK])

        self.assertFalse(form.is_valid())
        self.assertIn("body", form.errors)
        self.assertIn("fallback_section", form.errors)

    def test_raw_html_is_accepted_from_staff_with_permission(self) -> None:
        self.editor.has_html_permission = True
        self.editor.save()

        form = self.form(body=[RAW_HTML_BLOCK], fallback_section=[RAW_HTML_BLOCK])

        self.assertTrue(form.is_valid(), msg=f"Form errors: {form.errors}")

    def test_content_without_raw_html_needs_no_permission(self) -> None:
        form = self.form(body=[RICH_TEXT_BLOCK], fallback_section=[RICH_TEXT_BLOCK])

        self.assertTrue(form.is_valid(), msg=f"Form errors: {form.errors}")
