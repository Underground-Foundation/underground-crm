"""
Tests for asking /api/me/ which mailing-list tags the visitor carries (?has-tag=<slug>).

A subscription form uses this to show whether its visitor is already on the list, but every
other tag on a person is the organization's own business, so the endpoint answers only
about the tags whitelisted in SELF_QUERYABLE_TAGS.
"""

from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from underground_crm import settings as base_settings
from underground_crm.me_token import read_me_token
from underground_crm.models import Person
from underground_crm.models.person import Tag
from underground_crm.test.verified_comments import VerifiedCommentMixin

NEWSLETTER_TAG_NAME = "Weekly newsletter"
# A tag that's only visible to staff, not the tagged person.
INTERNAL_TAG_NAME = "Heckled the candidate"


@override_settings(SELF_QUERYABLE_TAGS=[NEWSLETTER_TAG_NAME])
class SelfQueryableTagsTest(VerifiedCommentMixin, APITestCase):
    def setUp(self) -> None:
        self.newsletter_tag = Tag.objects.create(name=NEWSLETTER_TAG_NAME)
        self.internal_tag = Tag.objects.create(name=INTERNAL_TAG_NAME)
        self.supporter = Person.objects.create_user(
            email="maria.lopez@example.com", password="correct-horse-battery"
        )
        self.supporter.tags.add(self.newsletter_tag, self.internal_tag)
        self.client.force_authenticate(user=self.supporter)

    def _ask_about(self, *tags: Tag) -> list[str]:
        response = self.client.get(reverse("me"), {"has-tag": [tag.slug for tag in tags]})
        self.assertEqual(response.status_code, 200, response.content)
        return read_me_token(response.data["token"])["tags"]

    def test_a_whitelisted_tag_the_visitor_carries_is_reported(self) -> None:
        self.assertEqual(self._ask_about(self.newsletter_tag), [self.newsletter_tag.slug])

    def test_any_other_tag_is_never_exposed(self) -> None:
        self.assertEqual(
            self._ask_about(self.newsletter_tag, self.internal_tag),
            [self.newsletter_tag.slug],
            "The visitor carries both tags, but only the whitelisted one may be revealed.",
        )
        self.assert_claim_is_marked(
            module=base_settings, declaration="SELF_QUERYABLE_TAGS =", stems=("never", "exposed")
        )
