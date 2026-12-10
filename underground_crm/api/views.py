from typing import cast

from django.conf import settings
from django.db.models import Model
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import mixins
from rest_framework.decorators import (
    api_view,
    permission_classes,
)
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import (
    AllowAny,
    IsAuthenticated,
)
from rest_framework.response import Response
from rest_framework.viewsets import (
    GenericViewSet,
    ModelViewSet,
)

from .. import people_permissions
from ..me_token import make_me_token
from ..models import (
    Address,
    Donation,
    Engagement,
    Interaction,
    Membership,
    PersonNote,
    Tag,
)
from ..scoped_person_permission import ScopedPersonPermission
from .permissions import (
    HasModelPermission,
    HasModelPermissionOrFilterGrant,
    IsCRMStaff,
    get_model_permission,
)
from .serializers import (
    AddressSerializer,
    DonationSerializer,
    EngagementSerializer,
    InteractionSerializer,
    MembershipSerializer,
    PersonNoteSerializer,
    TagSerializer,
    UnverifiedAddressSerializer,
)


class CRMStaffModelViewSet(ModelViewSet):
    """Staff use these with Django's ordinary permissions on the model, which cover every record."""

    permission_classes = [IsCRMStaff, HasModelPermission]


class PersonRecordViewSet(CRMStaffModelViewSet):
    """
    This serves records about one person each. Staff whose model permissions cover every record
    use it as before. Anybody else sees only the records about people their filter grants
    cover, as on a person's page in the admin, and may add one only about a person they may
    write about. They are always recorded as its author.

    Records can be narrowed down to one person with "?person=<id>".
    """

    permission_classes = [IsCRMStaff, HasModelPermissionOrFilterGrant]
    model: type[Model]
    author_field: str
    # This is the permission over a person that lets somebody without the model permission
    # read the records about them.
    permission_to_read: ScopedPersonPermission
    # This is the permission over a person that lets somebody without the model permission add
    # a record about them.
    permission_to_add: ScopedPersonPermission

    def _holds_model_permission(self, *actions: str) -> bool:
        return any(
            self.request.user.has_perm(get_model_permission(self.model, action))
            for action in actions
        )

    def get_queryset(self):
        records = self.model.objects.all()
        if not self._holds_model_permission("view", "change"):
            records = records.filter(
                person__in=people_permissions.get_people_covered_by_permission(
                    self.request.user, self.permission_to_read
                )
            )
        person_id = self.request.query_params.get("person")
        if person_id:
            records = records.filter(person_id=person_id)
        return records

    def perform_create(self, serializer) -> None:
        if self._holds_model_permission("add"):
            serializer.save()
            return
        person = serializer.validated_data["person"]
        if not self.request.user.has_perm(
            f"{people_permissions.APP_LABEL}.{self.permission_to_add}", person
        ):
            raise PermissionDenied(_("You may not add this record about that person."))
        serializer.save(**{self.author_field: self.request.user})


class TagViewSet(CRMStaffModelViewSet):
    queryset = Tag.objects.all()
    serializer_class = TagSerializer


class PersonNoteViewSet(PersonRecordViewSet):
    # As in the admin, minimal reading is enough to read the notes, but not to add one.
    model = PersonNote
    serializer_class = PersonNoteSerializer
    author_field = "created_by"
    permission_to_read = ScopedPersonPermission.MINIMAL_READING
    permission_to_add = ScopedPersonPermission.WRITING_NOTES


class InteractionViewSet(PersonRecordViewSet):
    model = Interaction
    serializer_class = InteractionSerializer
    author_field = "author"
    permission_to_read = ScopedPersonPermission.FULL_READING
    permission_to_add = ScopedPersonPermission.WRITING_NOTES


class EngagementViewSet(CRMStaffModelViewSet):
    serializer_class = EngagementSerializer

    def get_queryset(self):
        qs = Engagement.objects.all()
        person_id = self.request.query_params.get("person")
        if person_id:
            qs = qs.filter(person_id=person_id)
        return qs


class DonationViewSet(CRMStaffModelViewSet):
    serializer_class = DonationSerializer

    def get_queryset(self):
        qs = Donation.objects.all()
        person_id = self.request.query_params.get("person")
        if person_id:
            qs = qs.filter(person_id=person_id)
        return qs


class AddressViewSet(CRMStaffModelViewSet):
    queryset = Address.objects.all()
    serializer_class = AddressSerializer


class MembershipViewSet(mixins.CreateModelMixin, mixins.DestroyModelMixin, GenericViewSet):
    """
    Self-service create/delete of the requesting visitor's own memberships —
    unlike every other viewset in this module, this is not a CRM-staff
    endpoint, so it carries IsAuthenticated rather than IsCRMStaff, and
    get_queryset never lets a visitor address a membership beyond their own.
    No list/retrieve/update: the RegistrationPage's memberships section is
    the visitor-facing read surface, and the page's own "Cancel membership"
    button (see views.membership.cancel_membership_view) softly expires a
    membership rather than deleting the record, so a delete through this API
    is a distinct, harder action from a page cancellation.
    """

    serializer_class = MembershipSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return Membership.objects.filter(person=self.request.user)

    def perform_create(self, serializer):
        serializer.save(person=self.request.user, started_at=timezone.now())


@ensure_csrf_cookie
@api_view(["GET"])
@permission_classes([AllowAny])
def me(request):
    """
    This allows a page to learn the identity of a visitor − when the API call is made, the
    browser automatically attaches the session cookie, which is inaccessible to the page,
    since it's HTTP-only.

    Besides responding with the caller's profile information, this endpoint also gives the
    visitor a CSRF cookie.

    Both parts of the response are needed for a shared problem: most of our pages are cached,
    and if we cache a page for Alice, we need to revise some aspects when we serve it to Bob.

    The CSRF cookie lasts for months ✅; we do not need to get a new one for each page load.

    The profile information is answered as a JSON Web Token in {"token": …}, which the islands
    keep in browser storage and verify with the public key whenever they read it back. See
    underground_crm.me_token.
    """
    if not request.user.is_authenticated:
        return _respond_with_token({"authenticated": False})

    user = cast(settings.AUTH_USER_MODEL, request.user)
    data: dict = {
        "authenticated": True,
        "name": user.full_name,
        "first_name": user.first_name,
        "preferred_name": user.preferred_name,
        "last_name": user.last_name,
        "email_address": user.email,
    }

    # ?has-tag=<slug> (repeatable) lets subscription UI ask whether the
    # visitor already carries specific mailing-list tags without a page render
    # leaking user-specific state. Only tags whitelisted in
    # SELF_QUERYABLE_TAGS may be asked about, for the reason given beside that
    # setting. The response lists
    # the slugs of the queried, whitelisted tags the visitor carries;
    # anything else (not carried, not whitelisted, misspelt) is simply absent.
    queried_slugs = request.GET.getlist("has-tag")
    if queried_slugs:
        data["tags"] = sorted(
            user.tags.filter(
                slug__in=queried_slugs, name__in=settings.SELF_QUERYABLE_TAGS
            ).values_list("slug", flat=True)
        )

    if request.GET.get("context") == "billing":
        billing = user.billing_address
        data.update(
            {
                "middle_name": user.middle_name,
                "phone": str(user.mobile_number or user.phone_number),
                "billing_address": UnverifiedAddressSerializer(billing).data if billing else None,
            }
        )
        for attr, key in [
            ("home_address", "home_address"),
            ("mailing_address", "mailing_address"),
            ("registered_address", "registered_address"),
        ]:
            addr = getattr(user, attr)
            if addr is None:
                data[key] = None
            else:
                entry = dict(UnverifiedAddressSerializer(addr).data)
                entry["same_as_billing"] = bool(billing and addr.is_equivalent(billing))
                data[key] = entry

    return _respond_with_token(data)


def _respond_with_token(claims: dict) -> Response:
    return Response({"token": make_me_token(claims, issued_at=timezone.now())})
