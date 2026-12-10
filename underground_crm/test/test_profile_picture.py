"""
Copying an identity provider's profile picture into our own media storage,
and showing it on the Person admin change form.

The provider is played by a local HTTP server, so the import task makes a real
request rather than a mocked one. It serves a small JPEG portrait, an expired
URL (LinkedIn answers a request for an expired signed URL with 403 Forbidden)
and a login page served in place of the picture.
"""

import random
import shutil
import string
import tempfile
import threading
from datetime import (
    datetime,
    timezone,
)
from http import HTTPStatus
from http.server import (
    BaseHTTPRequestHandler,
    ThreadingHTTPServer,
)
from io import BytesIO
from pathlib import PurePosixPath
from unittest import mock

import django.test
from allauth.socialaccount.models import (
    SocialAccount,
    SocialLogin,
)
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import RequestFactory
from django.urls import reverse
from PIL import Image

from underground_crm.social_adapters import PersonSocialAccountAdapter
from underground_crm.tasks import (
    PROFILE_PICTURE_TIMESTAMP_FORMAT,
    import_profile_picture,
)

Person = get_user_model()

PORTRAIT_PATH = "/dms/image/v2/D5603AQH/profile-displayphoto-shrink_200_200/0/portrait.jpg"
EXPIRED_PATH = "/dms/image/v2/C4E03AQF/profile-displayphoto-shrink_200_200/0/expired.jpg"
LOGIN_PAGE_PATH = "/dms/image/v2/B5603AQG/profile-displayphoto-shrink_200_200/0/login.jpg"

PORTRAIT_SIZE = (200, 200)
PORTRAIT_COLOR = (182, 140, 110)


def _portrait_jpeg() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", PORTRAIT_SIZE, PORTRAIT_COLOR).save(buffer, format="JPEG")
    return buffer.getvalue()


PORTRAIT_JPEG = _portrait_jpeg()
IMPORTED_AT = datetime(2026, 10, 13, 0, 15, 23, tzinfo=timezone.utc)
LOGIN_PAGE_HTML = b"<!doctype html><title>Sign in</title><form>Sign in to continue</form>"


class _ProviderHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 (the name BaseHTTPRequestHandler dispatches to)
        if self.path == PORTRAIT_PATH:
            self._respond(HTTPStatus.OK, "image/jpeg", PORTRAIT_JPEG)
        elif self.path == LOGIN_PAGE_PATH:
            self._respond(HTTPStatus.OK, "text/html; charset=utf-8", LOGIN_PAGE_HTML)
        else:
            self._respond(HTTPStatus.FORBIDDEN, "text/plain", b"Forbidden")

    def _respond(self, status: HTTPStatus, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:  # pylint: disable=redefined-builtin
        pass


class ImportProfilePictureTest(django.test.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.media_root = tempfile.mkdtemp()
        cls.media_override = django.test.override_settings(MEDIA_ROOT=cls.media_root)
        cls.media_override.enable()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _ProviderHandler)
        cls.provider_url = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.media_override.disable()
        shutil.rmtree(cls.media_root, ignore_errors=True)
        super().tearDownClass()

    def setUp(self) -> None:
        self.person = Person.objects.create_user(
            email="priya.raman@example.com",
            password="correct-horse-battery",
            first_name="Priya",
            last_name="Raman",
        )

    def test_stores_the_picture_under_profiles(self) -> None:
        import_profile_picture(
            str(self.person.pk), self.provider_url + PORTRAIT_PATH, now=IMPORTED_AT
        )

        self.person.refresh_from_db()
        timestamp = IMPORTED_AT.strftime(PROFILE_PICTURE_TIMESTAMP_FORMAT)
        self.assertEqual(
            PurePosixPath(self.person.profile_picture_file.name),
            PurePosixPath("profiles") / f"{self.person.pk}_{timestamp}.jpg",
            "The picture should be stored under profiles/, named after the person and "
            "the time of the import, with the extension of the format Pillow found in it",
        )
        with self.person.profile_picture_file.open("rb") as stored:
            self.assertEqual(
                stored.read(),
                PORTRAIT_JPEG,
                "The stored file should hold exactly the bytes the provider served",
            )

    def test_an_expired_url_stores_nothing(self) -> None:
        import_profile_picture(str(self.person.pk), self.provider_url + EXPIRED_PATH)

        self.person.refresh_from_db()
        self.assertFalse(
            self.person.profile_picture_file,
            "A URL the provider refuses to serve (as LinkedIn does once a signed URL "
            "expires) should leave the person without a stored picture",
        )

    def test_a_page_served_in_place_of_the_picture_stores_nothing(self) -> None:
        import_profile_picture(str(self.person.pk), self.provider_url + LOGIN_PAGE_PATH)

        self.person.refresh_from_db()
        self.assertFalse(
            self.person.profile_picture_file,
            "An HTML login page served from the picture's URL must not be stored as a "
            "profile picture",
        )


class PersonAdminProfilePictureTest(django.test.TestCase):
    """The change form shows our own copy of the picture, once it has one."""

    def setUp(self) -> None:
        self.media_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media_root, ignore_errors=True)
        media_override = django.test.override_settings(MEDIA_ROOT=self.media_root)
        media_override.enable()
        self.addCleanup(media_override.disable)

        staff_user = Person.objects.create_user(
            email="membership.officer@example.com",
            password="correct-horse-battery",
            is_staff=True,
            is_superuser=True,
        )
        self.client.force_login(staff_user)
        self.person = Person.objects.create_user(
            email="priya.raman@example.com",
            password="correct-horse-battery",
            first_name="Priya",
            last_name="Raman",
        )
        self.change_url = reverse("admin:underground_crm_person_change", args=[self.person.pk])

    def test_shows_no_image_before_the_picture_is_imported(self) -> None:
        response = self.client.get(self.change_url)

        self.assertNotContains(
            response,
            'alt="Profile picture"',
            msg_prefix="With no stored picture, the change form should show no image "
            "rather than a broken one",
        )

    def test_shows_the_stored_picture(self) -> None:
        timestamp = IMPORTED_AT.strftime(PROFILE_PICTURE_TIMESTAMP_FORMAT)
        self.person.profile_picture_file.save(
            f"{self.person.pk}_{timestamp}.jpg", ContentFile(PORTRAIT_JPEG), save=True
        )

        response = self.client.get(self.change_url)

        self.assertContains(
            response,
            f'<img src="{self.person.profile_picture_file.url}"',
            msg_prefix="The change form should show the picture from our media storage",
        )


GOOGLE_CLIENT_ID = (
    f"{''.join(random.choices(string.digits + '-', k=12))}.apps.googleusercontent.com"
)

# pre_social_login asks allauth for the provider, and allauth refuses unless an
# app is configured for it. Settings only configure one when the provider's
# client ID and secret are set (they aren't in CI), so the tests supply their
# own rather than depending on the environment. Replacing the providers outright
# also stops a locally configured app from making the lookup ambiguous.
TEST_SOCIAL_PROVIDERS = {
    "facebook": {
        "APP": {"client_id": "1093847562019384", "secret": "test-facebook-app-secret"},
    },
    "google": {
        "APP": {
            "client_id": GOOGLE_CLIENT_ID,
            "secret": "test-google-client-secret",
        },
    },
}


@django.test.override_settings(SOCIALACCOUNT_PROVIDERS=TEST_SOCIAL_PROVIDERS)
class SocialLoginQueuesPictureImportTest(django.test.TestCase):
    """
    A login that signs in to an existing Person (as one connected by a matching
    email address does) never reaches save_user, so pre_social_login queues the
    import instead.
    """

    FACEBOOK_PICTURE_URL = "https://platform-lookaside.fbsbx.com/portrait.jpg"
    GOOGLE_PICTURE_URL = (
        "https://lh3.googleusercontent.com/a/"
        f"{''.join(random.choices(string.ascii_letters + string.digits, k=24))}=s96-c"
    )
    GOOGLE_SUBJECT = "".join(random.choices(string.digits, k=21))

    def setUp(self) -> None:
        self.person = Person.objects.create_user(
            email="priya.raman@example.com", password="correct-horse-battery"
        )
        self.adapter = PersonSocialAccountAdapter()

    def _facebook_login(self, user: Person) -> SocialLogin:
        return SocialLogin(
            user=user,
            account=SocialAccount(
                provider="facebook",
                uid="1234",
                extra_data={
                    "id": "1234",
                    "email": user.email,
                    "picture": {"data": {"url": self.FACEBOOK_PICTURE_URL}},
                },
            ),
        )

    def _google_login(self, user: Person, with_picture: bool = True) -> SocialLogin:
        extra_data = {
            "sub": self.GOOGLE_SUBJECT,
            "email": user.email,
            "email_verified": True,
            "given_name": "Priya",
            "family_name": "Raman",
        }
        if with_picture:
            extra_data["picture"] = self.GOOGLE_PICTURE_URL
        return SocialLogin(
            user=user,
            account=SocialAccount(
                provider="google",
                uid=self.GOOGLE_SUBJECT,
                extra_data=extra_data,
            ),
        )

    def _pre_social_login(self, sociallogin: SocialLogin) -> mock.MagicMock:
        with mock.patch("underground_crm.social_adapters.async_task") as async_task:
            with self.captureOnCommitCallbacks(execute=True):
                self.adapter.pre_social_login(RequestFactory().get("/"), sociallogin)
        return async_task

    def test_queues_the_import_for_an_existing_person_without_a_picture(self) -> None:
        async_task = self._pre_social_login(self._facebook_login(self.person))

        async_task.assert_called_once_with(
            "underground_crm.tasks.import_profile_picture",
            str(self.person.pk),
            self.FACEBOOK_PICTURE_URL,
        )

    def test_queues_the_import_of_a_google_picture(self) -> None:
        # allauth's GoogleProvider leaves "picture" out of its common fields, so
        # this only passes if the adapter reads it from the raw extra_data.
        async_task = self._pre_social_login(self._google_login(self.person))

        async_task.assert_called_once_with(
            "underground_crm.tasks.import_profile_picture",
            str(self.person.pk),
            self.GOOGLE_PICTURE_URL,
        )

    def test_a_google_login_without_a_picture_is_logged_and_queues_nothing(self) -> None:
        # Google never guarantees the "picture" claim (see _google_picture_url).
        with self.assertLogs("underground_crm.social_adapters", level="WARNING") as logs:
            async_task = self._pre_social_login(self._google_login(self.person, with_picture=False))

        async_task.assert_not_called()
        self.assertIn("No picture was found", logs.output[0])

    def test_leaves_an_existing_person_who_has_a_picture_alone(self) -> None:
        self.person.profile_picture_file.save("existing.jpg", ContentFile(PORTRAIT_JPEG))
        self.addCleanup(self.person.profile_picture_file.delete, save=False)

        async_task = self._pre_social_login(self._facebook_login(self.person))

        async_task.assert_not_called()

    def test_leaves_a_signup_to_save_user(self) -> None:
        async_task = self._pre_social_login(self._facebook_login(Person(email="new@example.com")))

        async_task.assert_not_called()
