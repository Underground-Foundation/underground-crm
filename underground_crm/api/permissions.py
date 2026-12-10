from django.db.models import Model
from rest_framework.permissions import (
    SAFE_METHODS,
    BasePermission,
    DjangoModelPermissions,
)

from underground_crm import people_permissions


class IsCRMStaff(BasePermission):
    """
    Allows access only to authenticated CRM staff/admin users.

    This serves as a centralized hook for future Role-Based Access Control (RBAC)
    checks on administrative endpoints.
    """

    def has_permission(self, request, view) -> bool:
        return bool(request.user and request.user.is_authenticated and request.user.is_staff)


class HasModelPermission(DjangoModelPermissions):
    """
    Allows each action only to somebody holding Django's ordinary permission for it on the
    view's model, such as "view_donation" to list donations. These permissions apply to every
    record of the model, so they are the same ones that the Django admin asks for.

    DRF's own class asks for no permission to read, so reading is added here. Like the admin,
    it lets somebody who may change the records read them too.
    """

    def has_permission(self, request, view) -> bool:
        if request.method not in SAFE_METHODS:
            return super().has_permission(request, view)
        if not request.user or not request.user.is_authenticated:
            return False
        return any(
            request.user.has_perm(get_model_permission(self._queryset(view).model, action))
            for action in ("view", "change")
        )


def get_model_permission(model: type[Model], action: str) -> str:
    """Return the name of Django's ordinary permission for this action on the model, such as
    "underground_crm.view_donation"."""
    options = model._meta
    return f"{options.app_label}.{action}_{options.model_name}"


class HasModelPermissionOrFilterGrant(HasModelPermission):
    """
    This is for records about one person, such as notes, which a filter grant can open as well.

    Somebody without the model permission is let in to read if they may read anybody through a
    filter, and to add a record if they may write about anybody. The view then decides which
    records they see, and whether they may add one about the person they name. Changing or
    deleting a record always needs the model permission, as it does in the admin.
    """

    def has_permission(self, request, view) -> bool:
        if super().has_permission(request, view):
            return True
        if request.method in SAFE_METHODS:
            return people_permissions.has_any_grant(request.user)
        if request.method == "POST":
            return people_permissions.has_any_writing_grant(request.user)
        return False
