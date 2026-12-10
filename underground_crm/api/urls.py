from django.urls import (
    include,
    path,
)
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import (
    TokenObtainPairView,
    TokenRefreshView,
)

from .discord_membership import discord_membership
from .views import (
    AddressViewSet,
    DonationViewSet,
    EngagementViewSet,
    InteractionViewSet,
    MembershipViewSet,
    PersonNoteViewSet,
    TagViewSet,
    me,
)

router = DefaultRouter()
router.register("tags", TagViewSet, basename="tag")
router.register("notes", PersonNoteViewSet, basename="note")
router.register("interactions", InteractionViewSet, basename="interaction")
router.register("engagements", EngagementViewSet, basename="engagement")
router.register("donations", DonationViewSet, basename="donation")
router.register("addresses", AddressViewSet, basename="address")
router.register("memberships", MembershipViewSet, basename="membership")

urlpatterns = [
    path(
        "integrations/discord/membership/<str:discord_id>/",
        discord_membership,
        name="discord-membership",
    ),
    path("", include(router.urls)),
    path("me/", me, name="me"),
    path("token/", TokenObtainPairView.as_view(), name="token_obtain_pair"),
    path("token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
]
