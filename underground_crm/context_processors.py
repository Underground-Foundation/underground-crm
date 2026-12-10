from allauth.socialaccount.models import SocialApp
from django.conf import settings
from django.contrib.sites.shortcuts import get_current_site
from django.core.cache import cache
from django.db.models import Q
from django.http import HttpRequest

from .me_token import get_public_jwk

SOCIAL_APP_LOOKUP_CACHE_SECONDS = 60


def _oauth_providers_configured_in_database(
    request: HttpRequest, candidates: list[str]
) -> list[str]:
    """Returns those of ``candidates`` (public provider IDs) that have an OAuth
    ("social") application in the database for the current site, as added at
    /django-admin/socialaccount/socialapp/.

    A "social" application identifies its provider by ``provider`` alone (e.g. ``"google"``),
    or, for a subprovider of OpenID Connect such as LinkedIn, by ``provider_id``; the same
    precedence as allauth's own lookup, in ``DefaultSocialAccountAdapter.list_apps()``."""
    cache_key = (
        f"underground_crm:social_providers_in_database:{get_current_site(request).pk}:"
        + ",".join(candidates)
    )

    def look_up() -> list[str]:
        apps = SocialApp.objects.on_site(request).filter(
            Q(provider__in=candidates) | Q(provider_id__in=candidates)
        )
        found = {
            provider_id or provider
            for provider, provider_id in apps.values_list("provider", "provider_id")
        }
        return [name for name in candidates if name in found]

    return cache.get_or_set(cache_key, look_up, timeout=SOCIAL_APP_LOOKUP_CACHE_SECONDS)


def enabled_social_providers(request: HttpRequest) -> dict:
    """Exposes to every template, as ``enabled_social_providers``, the public ID of each
    provider in POSSIBLE_SOCIAL_PROVIDERS that is configured either in the environment
    (CONFIGURED_SOCIAL_PROVIDERS) or as a social application in the database.

    The database is consulted only for the providers that the environment leaves out."""
    env_configured = settings.CONFIGURED_SOCIAL_PROVIDERS
    env_unconfigured = [
        name for name in settings.POSSIBLE_SOCIAL_PROVIDERS if name not in env_configured
    ]
    db_configured = (
        _oauth_providers_configured_in_database(request, env_unconfigured)
        if env_unconfigured
        else []
    )
    return {
        "enabled_social_providers": [
            name
            for name in settings.POSSIBLE_SOCIAL_PROVIDERS
            if name in env_configured or name in db_configured
        ]
    }


def session_settings(request: HttpRequest) -> dict:
    """Exposes session-related settings to every template. Anyone else using the cache needs to know a suitable
    duration for their own values to last."""
    return {"session_cookie_age": settings.SESSION_COOKIE_AGE}


def me_token_settings(request: HttpRequest) -> dict:
    """
    Exposes the public key that verifies the tokens from /api/me/, so that a page can give it to
    the islands that read them. It is the same for every visitor, so cached pages can carry it.
    """
    return {"me_token_public_jwk": get_public_jwk()}
