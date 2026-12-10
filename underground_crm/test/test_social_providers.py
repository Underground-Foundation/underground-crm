import secrets

import django.test
from allauth.socialaccount.models import SocialApp
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.test import (
    RequestFactory,
    override_settings,
)

from underground_crm.context_processors import enabled_social_providers

# A cache that is local to this process, rather than the shared Redis cache, so that clearing
# it before each test discards no one else's entries. LocMemCache keeps its entries for the
# life of the process (they are keyed by LOCATION), so they survive from one test to the next
# unless they are cleared.
ISOLATED_CACHE = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "test_social_providers",
    }
}


def _add_social_app(provider: str, provider_id: str = "", site: Site | None = None) -> SocialApp:
    app = SocialApp.objects.create(
        provider=provider,
        provider_id=provider_id,
        name=f"{provider_id or provider} {secrets.token_hex(3)}",
        client_id=secrets.token_hex(8),
        secret=secrets.token_hex(16),
    )
    app.sites.add(site or Site.objects.get_current())
    return app


@override_settings(
    CACHES=ISOLATED_CACHE,
    POSSIBLE_SOCIAL_PROVIDERS=["discord", "facebook", "google", "linkedin"],
    CONFIGURED_SOCIAL_PROVIDERS=["discord"],
)
class EnabledSocialProvidersTest(django.test.TestCase):
    def setUp(self) -> None:
        # Otherwise, a lookup cached by an earlier test would hide the social applications
        # that this test adds.
        cache.clear()

    def _enabled(self) -> list[str]:
        return enabled_social_providers(RequestFactory().get("/"))["enabled_social_providers"]

    def test_provider_configured_in_environment_is_enabled(self) -> None:
        self.assertEqual(self._enabled(), ["discord"])

    def test_provider_configured_in_database_is_enabled(self) -> None:
        _add_social_app("google")
        self.assertEqual(self._enabled(), ["discord", "google"])

    def test_openid_connect_subprovider_is_identified_by_provider_id(self) -> None:
        _add_social_app("openid_connect", provider_id="linkedin")
        self.assertEqual(self._enabled(), ["discord", "linkedin"])

    def test_social_app_of_another_site_is_ignored(self) -> None:
        other_site = Site.objects.create(
            domain=f"{secrets.token_hex(4)}.example.com", name="Another site"
        )
        _add_social_app("facebook", site=other_site)
        self.assertEqual(self._enabled(), ["discord"])

    def test_database_lookup_is_cached(self) -> None:
        self._enabled()
        _add_social_app("google")
        with self.assertNumQueries(0):
            self.assertEqual(
                self._enabled(),
                ["discord"],
                "A social application added since the last lookup appears only once the cache expires.",
            )

    @override_settings(CONFIGURED_SOCIAL_PROVIDERS=["discord", "facebook", "google", "linkedin"])
    def test_database_is_not_consulted_when_environment_configures_every_provider(self) -> None:
        with self.assertNumQueries(0):
            self.assertEqual(self._enabled(), ["discord", "facebook", "google", "linkedin"])
