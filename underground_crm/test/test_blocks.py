"""
Tests for contains_raw_html(), which finds a Raw HTML block wherever it is
nested in a StreamField's content.
"""

from django.test import SimpleTestCase
from wagtail.blocks import (
    CharBlock,
    ListBlock,
    RawHTMLBlock,
    StreamBlock,
    StructBlock,
)

from underground_crm.blocks import contains_raw_html


def column_block() -> StreamBlock:
    return StreamBlock([("text", CharBlock()), ("html", RawHTMLBlock())])


class ContainsRawHtmlTest(SimpleTestCase):
    def setUp(self) -> None:
        # A stream of structs whose fields include a list of streams, so that
        # each kind of container block is traversed on the way to the HTML.
        self.stream_block = StreamBlock(
            [
                ("text", CharBlock()),
                ("html", RawHTMLBlock()),
                (
                    "columns",
                    StructBlock(
                        [
                            ("heading", CharBlock()),
                            ("columns", ListBlock(column_block())),
                        ]
                    ),
                ),
            ]
        )

    def stream_value(self, blocks: list[dict]):
        return self.stream_block.to_python(blocks)

    def columns(self, *column_blocks: list[dict]) -> dict:
        return {
            "type": "columns",
            "value": {"heading": "Columns", "columns": list(column_blocks)},
        }

    def test_top_level_raw_html_is_found(self) -> None:
        value = self.stream_value([{"type": "html", "value": "<iframe></iframe>"}])

        self.assertTrue(contains_raw_html(self.stream_block, value))

    def test_raw_html_nested_in_a_list_within_a_struct_is_found(self) -> None:
        value = self.stream_value(
            [
                {"type": "text", "value": "Introduction"},
                self.columns(
                    [{"type": "text", "value": "First column"}],
                    [{"type": "html", "value": "<iframe></iframe>"}],
                ),
            ]
        )

        self.assertTrue(contains_raw_html(self.stream_block, value))

    def test_content_without_raw_html_is_not_flagged(self) -> None:
        value = self.stream_value(
            [
                {"type": "text", "value": "Introduction"},
                self.columns([{"type": "text", "value": "Only column"}]),
            ]
        )

        self.assertFalse(contains_raw_html(self.stream_block, value))

    def test_empty_stream_is_not_flagged(self) -> None:
        self.assertFalse(contains_raw_html(self.stream_block, self.stream_value([])))
