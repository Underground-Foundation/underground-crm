"""Opt-in, minimal membership eligibility lookup for Discord integrations."""

import logging
from typing import Any
from uuid import UUID

from allauth.socialaccount.models import SocialAccount
from cachetools import cached
from django.conf import settings
from django.core.signals import setting_changed
from django.db.models import Q
from django.dispatch import receiver
from django.http import (
    HttpRequest,
    JsonResponse,
)
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from underground_crm.models import (
    Membership,
    MembershipType,
)

logger = logging.getLogger(__name__)


CONFIGURATION_SETTINGS = frozenset(
    {"DISCORD_MEMBERSHIP_INTEGRATION_TOKEN", "DISCORD_MEMBERSHIP_TYPE_ID"}
)


class IntegrationUnavailable(Exception):
    """The integration is disabled or misconfigured, so every lookup must fail closed."""

    def __init__(self, public_error: str) -> None:
        super().__init__(public_error)
        self.public_error = public_error


@cached({})
def get_membership_configuration() -> tuple[str, UUID]:
    """
    Return the integration token and membership type, or raise IntegrationUnavailable.

    Only a valid configuration is cached; cachetools does not cache exceptions, so a
    misconfiguration that is later corrected (such as creating the membership type)
    takes effect without a restart.
    """
    token = getattr(settings, "DISCORD_MEMBERSHIP_INTEGRATION_TOKEN", "")
    if not token or not isinstance(token, str):
        logger.error(
            "No valid DISCORD_MEMBERSHIP_INTEGRATION_TOKEN is configured for validating this request"
        )
        raise IntegrationUnavailable("Unavailable")
    elif len(token) < 32:
        logger.warning(
            "This token for DISCORD_MEMBERSHIP_INTEGRATION_TOKEN is too short to be secure: %s",
            token,
        )
        raise IntegrationUnavailable("Misconfigured")
    membership_type = getattr(settings, "DISCORD_MEMBERSHIP_TYPE_ID", "")
    if not membership_type:
        logger.error("No DISCORD_MEMBERSHIP_TYPE_ID is configured for checking this membership")
        raise IntegrationUnavailable("Unavailable")
    try:
        membership_type = UUID(str(membership_type))
    except (ValueError, TypeError, AttributeError):
        logger.error("The configured membership type %s is not a UUID", membership_type)
        raise IntegrationUnavailable("integration unavailable")
    if not MembershipType.objects.filter(pk=membership_type).exists():
        logger.error("Membership type %s does not exist", membership_type)
        raise IntegrationUnavailable("integration unavailable")
    return token, membership_type


@receiver(setting_changed)
def clear_membership_configuration(*, setting: str, **kwargs: Any) -> None:
    """Forget the cached configuration when a test overrides one of its settings."""
    if setting in CONFIGURATION_SETTINGS:
        get_membership_configuration.cache_clear()


@never_cache
@require_GET
def discord_membership(request: HttpRequest, discord_id: str) -> JsonResponse:
    """Reveal only eligibility to a dedicated integration credential."""
    try:
        token, membership_type = get_membership_configuration()
    except IntegrationUnavailable as unavailable:
        return JsonResponse({"error": unavailable.public_error}, status=503)

    authorization = request.headers.get("Authorization", "")
    if not authorization or not constant_time_compare(authorization, f"Bearer {token}"):
        # Never log the presented header: it is either the real bearer token or a
        # near-miss that may still contain a useful secret.
        logger.error(
            "A request for checking Discord membership was unauthorized%s",
            "" if authorization else " (no bearer token)",
        )
        response = JsonResponse({"error": "unauthorized"}, status=401)
        response["WWW-Authenticate"] = "Bearer"
        return response

    # Do not accept display names or ambiguous provider identities.
    if not discord_id.isascii() or not discord_id.isdecimal() or not 17 <= len(discord_id) <= 20:
        return JsonResponse({"error": "invalid Discord ID"}, status=400)
    people = SocialAccount.objects.filter(provider="discord", uid=discord_id).values("user_id")
    now = timezone.now()
    eligible = (
        Membership.objects.filter(
            person_id__in=people,
            type_id=membership_type,
            started_at__lte=now,
            suspended_at__isnull=True,
            # A membership awaiting approval does not yet admit anyone.
            is_approved=True,
        )
        .filter(Q(expires_on__isnull=True) | Q(expires_on__gte=timezone.localdate(now)))
        .exists()
    )
    logger.info(
        "A request to check the membership of %s revealed that they are %s a member",
        discord_id,
        "indeed" if eligible else "not",
    )
    return JsonResponse({"eligible": eligible})
