from django.conf import settings
from django.http import HttpRequest


def enabled_social_providers(request: HttpRequest) -> dict:
    """
    Exposes ENABLED_SOCIAL_PROVIDERS to every template as ``enabled_social_providers``,
    and the Google client ID as ``google_client_id`` for Google's One Tap prompt, which
    names the client in the page itself (it is public, unlike the secret).
    """
    google_app = settings.SOCIALACCOUNT_PROVIDERS.get("google", {}).get("APP", {})
    return {
        "enabled_social_providers": settings.ENABLED_SOCIAL_PROVIDERS,
        "google_client_id": google_app.get("client_id", ""),
    }


def session_settings(request: HttpRequest) -> dict:
    """Exposes session-related settings to every template. Anyone else using the cache needs to know a suitable
    duration for their own values to last."""
    return {"session_cookie_age": settings.SESSION_COOKIE_AGE}
