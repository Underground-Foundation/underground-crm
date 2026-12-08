import logging
from typing import Any

from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.models import SocialLogin
from django.db import transaction
from django.http import HttpRequest
from django_q.tasks import async_task

logger = logging.getLogger(__name__)


class PersonSocialAccountAdapter(DefaultSocialAccountAdapter):
    """
    Bridges allauth's social account flow to the Person model.
    https://docs.allauth.org/en/latest/socialaccount/adapter.html

    Maps the common first_name / last_name keys from the provider's
    normalized data dict into the Person record when the provider supplies
    them, and queues an import of the provider's picture.  The parent class
    already handles email, so only these extra fields need special treatment
    here.

    The picture import is queued from two places, because allauth reaches a
    Person by two routes: save_user for a signup that creates the Person, and
    pre_social_login for a login that signs in to a Person who already exists
    (including one connected by a matching email address, see
    SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT).
    """

    def populate_user(
        self,
        request: HttpRequest,
        sociallogin: SocialLogin,
        data: dict[str, Any],
    ) -> Any:
        person = super().populate_user(request, sociallogin, data)
        if not person.first_name:
            person.first_name = data.get("first_name") or ""
        if not person.last_name:
            person.last_name = data.get("last_name") or ""
        # Not a database field: the provider's URL is only kept long enough for
        # save_user to hand it to the task that copies the picture.
        person._profile_picture_url = self._picture_url(sociallogin, data)
        return person

    def pre_social_login(self, request: HttpRequest, sociallogin: SocialLogin) -> None:
        """
        Queue a copy of the profile picture for an existing Person who doesn't
        have one yet. allauth has already looked up the Person by this point;
        a signup (no Person yet) is left to save_user.
        """
        super().pre_social_login(request, sociallogin)
        if not sociallogin.is_existing:
            return
        person = sociallogin.user
        if person.profile_picture_file:
            # The user already has a profile picture
            return
        provider = sociallogin.account.get_provider()
        data = provider.extract_common_fields(sociallogin.account.extra_data)
        url = self._picture_url(sociallogin, data)
        if url:
            self._queue_picture_import(str(person.pk), url)

    def save_user(
        self,
        request: HttpRequest,
        sociallogin: SocialLogin,
        form: Any = None,
    ) -> Any:
        """
        Queue a copy of the profile picture into our own media storage, since
        the provider's URL expires. This can't happen in populate_user, which
        runs before the Person has been saved; on_commit makes sure the task
        never looks for a Person whose signup was rolled back.
        """
        person = super().save_user(request, sociallogin, form)
        url = getattr(person, "_profile_picture_url", None)
        if url and not person.profile_picture_file:
            self._queue_picture_import(str(person.pk), url)
        return person

    @staticmethod
    def _queue_picture_import(person_id: str, url: str) -> None:
        transaction.on_commit(
            lambda: async_task("underground_crm.tasks.import_profile_picture", person_id, url)
        )

    def _picture_url(self, sociallogin: SocialLogin, data: dict[str, Any]) -> str | None:
        return (
            data.get("picture")
            or self._google_picture_url(sociallogin)
            or self._facebook_picture_url(sociallogin)
            or None
        )

    @staticmethod
    def _google_picture_url(sociallogin: SocialLogin) -> str | None:
        """
        allauth's GoogleProvider leaves the picture out of extract_common_fields, so it
        isn't present in `data`; its GoogleAccount.get_avatar_url reads it instead.

        Google says of the ID token's "picture" claim that it "is never guaranteed to be
        present":
        https://developers.google.com/identity/openid-connect/openid-connect#an-id-tokens-payload
        allauth says it is missing for somebody whose avatar is private, unless
        FETCH_USERINFO asks Google's userinfo endpoint for it, as settings.py does:
        https://docs.allauth.org/en/latest/socialaccount/providers/google.html
        """
        if sociallogin.account.provider != "google":
            return None
        result = sociallogin.account.get_provider_account().get_avatar_url() or None
        if not result:
            logger.warning(
                "No picture was found for %s: %s", sociallogin.user, sociallogin.account.extra_data
            )
        return result

    @staticmethod
    def _facebook_picture_url(sociallogin: SocialLogin) -> str | None:
        """
        Facebook's Graph API response nests the picture URL rather than exposing
        it as a top-level "picture" key, and allauth's FacebookProvider doesn't
        surface it via extract_common_fields, so it isn't present in `data`.
        Requires "picture.type(large)" to be requested via the FACEBOOK FIELDS
        setting; see SOCIALACCOUNT_PROVIDERS in settings.py.
        """
        if sociallogin.account.provider != "facebook":
            return None
        picture = sociallogin.account.extra_data.get("picture") or {}
        result = picture.get("data", {}).get("url") or None
        if not result:
            logger.warning(
                "No picture was found for %s: %s", sociallogin.user, sociallogin.account.extra_data
            )
        return result
