"""
Tests for /api/me/: the CSRF cookie that it gives a visitor, which the islands that POST read
their token from because cached pages cannot carry one, and the token that it answers with.
"""

from datetime import timedelta

from django.conf import settings
from django.urls import reverse
from rest_framework.test import APITestCase

from underground_crm.api import views
from underground_crm.me_token import read_me_token
from underground_crm.models import Person
from underground_crm.test.verified_comments import VerifiedCommentMixin

# The longest month, so that a lifetime longer than this is more than a month however the month
# is counted.
ONE_MONTH = timedelta(days=31)


class MeCsrfCookieLifetimeTest(VerifiedCommentMixin, APITestCase):
    def test_the_csrf_cookie_lasts_for_months(self) -> None:
        self.assertGreater(
            timedelta(seconds=settings.CSRF_COOKIE_AGE),
            ONE_MONTH,
            "The docstring of me() says that the CSRF cookie lasts for months, so that a page "
            "need not fetch a new one each time it loads.",
        )
        self.assertFalse(
            settings.CSRF_USE_SESSIONS,
            "With CSRF_USE_SESSIONS, the token is kept in the session rather than a cookie, "
            "so CSRF_COOKIE_AGE would not say how long it lasts.",
        )
        self.assert_docstring_claim_is_marked(
            documented=views.me, name="underground_crm.api.views.me", stems=("CSRF", "month")
        )

    def test_me_sets_a_csrf_cookie_with_that_lifetime(self) -> None:
        response = self.client.get(reverse("me"))

        self.assertEqual(response.status_code, 200, response.content)
        cookie = response.cookies.get(settings.CSRF_COOKIE_NAME)
        self.assertIsNotNone(
            cookie, "ensure_csrf_cookie on me() should set the cookie for an anonymous visitor."
        )
        self.assertEqual(
            int(cookie["max-age"]),
            settings.CSRF_COOKIE_AGE,
            "The cookie that the browser receives should last as long as CSRF_COOKIE_AGE says.",
        )


class MeTokenAnswerTest(APITestCase):
    def test_an_anonymous_visitor_is_told_that_they_are_not_authenticated(self) -> None:
        response = self.client.get(reverse("me"))

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(read_me_token(response.data["token"])["authenticated"], False)

    def test_a_supporter_is_told_who_they_are(self) -> None:
        supporter = Person.objects.create_user(
            email="tomasz.nowak@example.com", password="correct-horse-battery", first_name="Tomasz"
        )
        self.client.force_authenticate(user=supporter)

        response = self.client.get(reverse("me"))

        self.assertEqual(response.status_code, 200, response.content)
        claims = read_me_token(response.data["token"])
        self.assertEqual(claims["authenticated"], True)
        self.assertEqual(claims["email_address"], supporter.email)
        self.assertEqual(claims["first_name"], supporter.first_name)
