"""
Tests for the JSON Web Tokens that /api/me/ answers with, which the islands verify in the browser
with the public key that the pages carry.
"""

import json
import secrets
from datetime import timedelta
from random import randint

import jwt
from django.test import (
    SimpleTestCase,
    override_settings,
)
from django.utils import timezone

from underground_crm.me_token import (
    ALGORITHM,
    get_public_jwk,
    make_me_token,
    read_me_token,
)

# A session of some weeks, chosen at random to show that the token's lifetime follows the
# setting rather than any particular value.
SESSION_COOKIE_AGE = int(timedelta(weeks=randint(1, 8)).total_seconds())
SUPPORTER_CLAIMS = {
    "authenticated": True,
    "first_name": "Priya",
    "last_name": "Raman",
    "email_address": "priya.raman@example.com",
}


@override_settings(SESSION_COOKIE_AGE=SESSION_COOKIE_AGE)
class MeTokenTest(SimpleTestCase):
    def test_the_published_public_key_verifies_a_token(self) -> None:
        issued_at = timezone.now()
        token = make_me_token(SUPPORTER_CLAIMS, issued_at=issued_at)

        # This is what an island does in the browser: it has only the public key from the page.
        public_key = jwt.PyJWK(json.loads(get_public_jwk()), algorithm=ALGORITHM)
        claims = jwt.decode(token, public_key, algorithms=[ALGORITHM])

        self.assertEqual({key: claims[key] for key in SUPPORTER_CLAIMS}, SUPPORTER_CLAIMS)
        self.assertEqual(
            claims["exp"] - claims["iat"],
            SESSION_COOKIE_AGE,
            "The token should expire when a session begun at the same time would.",
        )

    def test_a_token_signed_with_another_key_is_refused(self) -> None:
        with override_settings(SECRET_KEY=secrets.token_urlsafe()):
            token_from_another_server = make_me_token(SUPPORTER_CLAIMS, issued_at=timezone.now())

        with self.assertRaises(
            jwt.InvalidSignatureError,
            msg="The key pair is derived from SECRET_KEY, so another SECRET_KEY signs differently.",
        ):
            read_me_token(token_from_another_server)

    def test_an_expired_token_is_refused(self) -> None:
        issued_before_the_session_would_have_ended = timezone.now() - timedelta(
            seconds=SESSION_COOKIE_AGE + 1
        )
        token = make_me_token(
            SUPPORTER_CLAIMS, issued_at=issued_before_the_session_would_have_ended
        )

        with self.assertRaises(jwt.ExpiredSignatureError):
            read_me_token(token)
