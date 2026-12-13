import random
from datetime import (
    datetime,
    timedelta,
)
from zoneinfo import ZoneInfo

import django.test
from django.conf import settings
from django.utils import (
    formats,
    translation,
)
from wagtail.models import Site

from underground_crm import settings as underground_settings
from underground_crm.models.pages import (
    EventPage,
    FeedPage,
)
from underground_crm.test.verified_comments import VerifiedCommentMixin

FRENCH_BROWSER_PREFERENCE = "fr-FR,fr;q=0.9"


class SiteLanguageTest(VerifiedCommentMixin, django.test.TestCase):
    """
    A visitor whose browser asks for French gets the language that the site chose, rather than
    Django's French dates and labels beside our English text.
    """

    def setUp(self):
        events = FeedPage(title="Events", slug="events")
        Site.objects.get(is_default_site=True).root_page.add_child(instance=events)
        self.start = datetime(
            2026, 12, random.randint(1, 31), 12, 0, tzinfo=ZoneInfo(settings.TIME_ZONE)
        )
        self.event_page = EventPage(
            title="Melbourne New Year's Eve lunch",
            slug="melbourne-nye-lunch",
            start_time=self.start,
            end_time=self.start + timedelta(hours=3),
        )
        events.add_child(instance=self.event_page)

    def test_browser_asking_for_french_gets_the_sites_language(self):
        self.assert_claim_has_checkmark(
            module=underground_settings, declaration="LANGUAGES = ", stems=("site's language",)
        )

        response = self.client.get(
            self.event_page.url, HTTP_ACCEPT_LANGUAGE=FRENCH_BROWSER_PREFERENCE
        )

        self.assertEqual(response["Content-Language"], settings.LANGUAGE_CODE)
        self.assertContains(response, f'<html lang="{settings.LANGUAGE_CODE}"')
        with translation.override(settings.LANGUAGE_CODE):
            start_in_the_sites_language = formats.date_format(self.start, "DATETIME_FORMAT")
        self.assertContains(
            response,
            start_in_the_sites_language,
            msg_prefix="The start time must be formatted in the site's language",
        )
