"""
This module handles permissions over people, granted through saved PeopleFilters.

A group (or a single person) is granted a permission on a PeopleFilter with django-guardian:

    assign_perm("underground_crm.full_writing", brunswick_staff, members_in_brunswick)

and the permission then applies to whoever the filter matches at (cached) the moment of
asking. Nothing needs to be re-synchronized when somebody moves into or out of Brunswick.

The possibilities are the members of ScopedPersonPermission, which are declared as permissions on
PeopleFilter:

- ``MINIMAL_READING`` allows reading the fields in MINIMAL_PERSON_READING_FIELDS, together with
  the person's tags, memberships and notes.
- ``FULL_READING`` allows reading every field, together with the person's tags, memberships,
  notes and interactions.
- ``WRITING_NOTES`` allows adding notes about the person and interactions with them.
- ``FULL_WRITING`` allows editing the person's fields (apart from SCOPED_PROTECTED_FIELDS) and
  adding notes and interactions. It implies ``FULL_READING`` and ``WRITING_NOTES``.

Writing of either kind implies minimal reading, because nobody can edit a record they are
not shown. Full writing implies full reading too, because nobody can edit fields they are
not shown. Writing notes does not imply full reading, and no kind of reading implies
any writing.

Administrators (``is_admin``) hold minimal reading and the writing of notes over
everybody, by virtue of that flag and without any grant. Any other permission must still be
granted to them.

These grants add to, and never replace, Django's ordinary model permissions. Somebody
holding "underground_crm.view_person" or "underground_crm.change_person" through
Django's usual permission boxes still reads or writes everybody, as before.

We avoid applying a ScopedPersonPermission as a global permission firstly by hiding it
from the Group administration page and secondly by setting ``accept_global_perms=False``
for django-guardian. This ensures that a ScopedPersonPermission for a Group will only be
applied to a specific PeopleFilter.
"""

import dataclasses
import functools
import logging
import operator
import uuid
from typing import Any

from cachetools import (
    TTLCache,
    cached,
)
from django.contrib.auth.backends import BaseBackend
from django.db.models import (
    BooleanField,
    ExpressionWrapper,
    Q,
    QuerySet,
    Value,
)
from guardian.shortcuts import get_objects_for_user

from underground_crm.models.filter import (
    PeopleFilter,
    PeopleFilterGroupPermission,
    PeopleFilterUserPermission,
)
from underground_crm.models.person import Person
from underground_crm.scoped_person_permission import ScopedPersonPermission

logger = logging.getLogger(__name__)

APP_LABEL = "underground_crm"

# These are the possibilities of ScopedPersonPermission that an administrator holds over everybody.
ADMINISTRATOR_PERMISSIONS: tuple[ScopedPersonPermission, ...] = (
    ScopedPersonPermission.MINIMAL_READING,
    ScopedPersonPermission.WRITING_NOTES,
)

# These are the fields of a person shown to staff who may only read them minimally ✅. Three are
# computed rather than stored, so that each reveals less than what it is computed from:
# "partial_email" (the admin's masked address, Person.partial_email_address) withholds the
# full email address, "age" withholds the date of birth, and "neighborhood" withholds the
# street address.
MINIMAL_PERSON_READING_FIELDS: tuple[str, ...] = (
    "id",
    "partial_email",
    "email_is_bad",
    "prefix",
    "first_name",
    "middle_name",
    "last_name",
    "suffix",
    "legal_name",
    "preferred_name",
    "phone_number",
    "mobile_number",
    "mobile_opt_in",
    "is_mobile_bad",
    "work_phone_number",
    "twitter_login",
    "facebook_username",
    "website",
    "age",
    "neighborhood",
    "do_not_call",
    "do_not_contact",
)

# These minimal fields are computed, so an administrator can only ever display them (not edit
# them) ✅.
COMPUTED_MINIMAL_FIELDS: tuple[str, ...] = ("id", "partial_email", "age", "neighborhood")

# These are the fields that a scoped writer may never change ✅, even with full writing
# permission.
# Changing the email address would let them take over the account through a password reset; the
# system fields would let them grant themselves or anybody else administrative powers; and the
# identifiers belong to other systems. The submitted address is a foreign key whose drop-down
# would list every address in the database.
SCOPED_PROTECTED_FIELDS: tuple[str, ...] = (
    "email",
    "password",
    "membership_number",
    "legacy_id",
    "submitted_address",
    "is_staff",
    "is_admin",
    "is_active",
    "is_superuser",
    "has_html_permission",
)

# These are the fields that only a superuser may change ✅. Superuser status is among them because
# anybody who could confer it could thereby make administrators.
SUPERUSER_ONLY_FIELDS: tuple[str, ...] = ("is_admin", "is_superuser")

# These are the names of per-user caches, kept on the user object for the life of one request,
# in the manner of Django's own ModelBackend (which caches on user._perm_cache). Without them,
# one admin page would repeat the same queries for every fieldset, inline and permission check.
_GRANTED_FILTERS_CACHE = "_people_filter_grants_cache"
_ACCESS_CACHE = "_people_filter_access_cache"


@dataclasses.dataclass(frozen=True)
class PersonAccess:
    """This describes what a staff member may do to one Person through a PeopleFilter,
    or by virtue of being an administrator.
    Global Django permissions and superuser status are not reflected here."""

    granted_minimal_reading: bool = False
    granted_full_reading: bool = False
    granted_writing_notes: bool = False
    granted_full_writing: bool = False

    @property
    def can_read_minimally(self) -> bool:
        return any(dataclasses.astuple(self))

    @property
    def can_read_fully(self) -> bool:
        # Full writing implies full reading ✅, because nobody can edit fields they are not shown.
        return self.granted_full_reading or self.granted_full_writing

    @property
    def can_read_notes(self) -> bool:
        return self.can_read_minimally

    @property
    def can_write_notes(self) -> bool:
        return self.granted_writing_notes or self.granted_full_writing

    @property
    def can_write_interactions(self) -> bool:
        return self.can_write_notes

    @property
    def can_write_fully(self) -> bool:
        return self.granted_full_writing


NO_ACCESS = PersonAccess()

# This maps each ScopedPersonPermission to the property of PersonAccess that says whether a user
# holds that permission over a person. Its keys are equal to their codenames.
_ACCESS_PROPERTY_BY_PERMISSION: dict[ScopedPersonPermission, str] = {
    ScopedPersonPermission.MINIMAL_READING: "can_read_minimally",
    ScopedPersonPermission.FULL_READING: "can_read_fully",
    ScopedPersonPermission.WRITING_NOTES: "can_write_notes",
    ScopedPersonPermission.FULL_WRITING: "can_write_fully",
}


@cached(TTLCache(maxsize=50, ttl=30))
def get_filters_granted_to_user(user: Any) -> dict[ScopedPersonPermission, list[PeopleFilter]]:
    """Return the PeopleFilters on which the current user holds each ScopedPersonPermission."""
    if not getattr(user, "is_active", False):
        return {permission: [] for permission in ScopedPersonPermission}
    cached = getattr(user, _GRANTED_FILTERS_CACHE, None)
    if cached is None:
        cached = {
            permission: list(
                get_objects_for_user(
                    user,
                    f"{APP_LABEL}.{permission}",
                    klass=PeopleFilter,
                    accept_global_perms=False,
                    with_superuser=False,
                )
            )
            for permission in ScopedPersonPermission
        }
        setattr(user, _GRANTED_FILTERS_CACHE, cached)
    return cached


def is_active_administrator(user: Any) -> bool:
    """Return whether the user is an administrator whose account is active. Anonymous visitors
    have no such flag, so they never are."""
    return bool(getattr(user, "is_active", False) and getattr(user, "is_admin", False))


def has_any_grant(user: Any) -> bool:
    """Return whether the user holds any ScopedPersonPermission over anybody."""
    return is_active_administrator(user) or any(get_filters_granted_to_user(user).values())


def has_any_writing_grant(user: Any) -> bool:
    """Return whether the user holds either of the writing permissions over anybody."""
    if is_active_administrator(user):
        return True
    filters = get_filters_granted_to_user(user)
    return bool(
        filters[ScopedPersonPermission.WRITING_NOTES]
        or filters[ScopedPersonPermission.FULL_WRITING]
    )


def _build_condition_matching_any_filter(filters: list[PeopleFilter]) -> Q:
    """Build a condition on Person matching whoever any of the filters matches. Each filter is
    applied in a subquery of its own, so that the joins of one cannot change the meaning of
    another, just as each is evaluated on its own evaluation page."""
    if not filters:
        return Q(pk__in=[])
    return functools.reduce(
        operator.or_,
        (Q(pk__in=f.apply(Person.objects.all()).values("pk")) for f in filters),
    )


def _is_implied_by_holding(
    permission: ScopedPersonPermission, held: tuple[ScopedPersonPermission, ...]
) -> bool:
    """Return whether somebody holding the permissions in "held" over a person also holds this
    one. PersonAccess decides, so that the implications are written down in one place only."""
    access = PersonAccess(**{f"granted_{p}": True for p in held})
    return getattr(access, _ACCESS_PROPERTY_BY_PERMISSION[permission])


def get_people_covered_by_permission(
    user: Any, permission: ScopedPersonPermission
) -> QuerySet[Person]:
    """
    Return the people over whom the user holds this ScopedPersonPermission, whether through a
    filter or as an administrator. It follows the same implications as PersonAccess, so a person
    is in the result exactly when ``user.has_perm(permission, person)`` is true. For example,
    asking for minimal reading returns everybody the user may read at all.
    """
    if is_active_administrator(user) and _is_implied_by_holding(
        permission, ADMINISTRATOR_PERMISSIONS
    ):
        return Person.objects.all()
    filters = {
        f.pk: f
        for granted, granted_filters in get_filters_granted_to_user(user).items()
        if _is_implied_by_holding(permission, (granted,))
        for f in granted_filters
    }
    return Person.objects.filter(_build_condition_matching_any_filter(list(filters.values())))


def get_people_readable_by_user(user: Any) -> QuerySet[Person]:
    """Return the people whom the user may read at least minimally. For an administrator, that
    is everybody."""
    return get_people_covered_by_permission(user, ScopedPersonPermission.MINIMAL_READING)


def get_access_to_person(user: Any, person: Person) -> PersonAccess:
    """Return what the user may do with this person, through the filters granted to them or
    as an administrator. The answer takes one query, and is cached on the user for the rest
    of the request."""
    if person.pk is None or not has_any_grant(user):
        return NO_ACCESS
    cache: dict[uuid.UUID, PersonAccess] = getattr(user, _ACCESS_CACHE, None) or {}
    if person.pk not in cache:
        filters = get_filters_granted_to_user(user)
        held_over_everybody = ADMINISTRATOR_PERMISSIONS if is_active_administrator(user) else ()
        row = (
            Person.objects.filter(pk=person.pk)
            .values(
                **{
                    permission: (
                        ExpressionWrapper(
                            _build_condition_matching_any_filter(filters[permission]),
                            BooleanField(),
                        )
                        if filters[permission] and permission not in held_over_everybody
                        else Value(permission in held_over_everybody, output_field=BooleanField())
                    )
                    for permission in ScopedPersonPermission
                }
            )
            .first()
        )
        cache[person.pk] = (
            PersonAccess(**{f"granted_{name}": bool(value) for name, value in row.items()})
            if row
            else NO_ACCESS
        )
        setattr(user, _ACCESS_CACHE, cache)
    return cache[person.pk]


def get_locked_filter_ids() -> set[uuid.UUID]:
    """
    Return the IDs of the filters that only superusers may change or delete: those on which any
    permission has been granted, and every filter that those embed, however deeply, since
    changing an embedded filter changes whom the outer one matches.
    """
    pending = set(PeopleFilterGroupPermission.objects.values_list("content_object_id", flat=True))
    pending |= set(PeopleFilterUserPermission.objects.values_list("content_object_id", flat=True))
    locked: set[uuid.UUID] = set()
    while pending:
        locked |= pending
        embedded: set[uuid.UUID] = set()
        for people_filter in PeopleFilter.objects.filter(pk__in=pending):
            embedded |= people_filter.get_embedded_filter_ids()
        pending = embedded - locked
    return locked


class PeopleFilterPermissionBackend(BaseBackend):
    """
    This backend answers one kind of question: may this user do this action to the target person
    object? For example, ``user.has_perm("underground_crm.full_reading", target_person)``.

    Django sends every ``has_perm`` call to each backend in AUTHENTICATION_BACKENDS in turn,
    and the answer is yes as soon as any backend says yes. This PeopleFilterPermissionBackend
    says yes only when the question names a ScopedPersonPermission and a target Person, and the
    requesting user holds that permission on a filter which matches the target person (or
    the requesting user is an administrator, and the scoped person permission is specified in
    ADMINISTRATOR_PERMISSIONS). It follows the implications set out in PersonAccess: for
    example, ``has_perm("underground_crm.minimal_reading", target_person)`` is true for somebody
    granted either kind of writing, so it asks whether the person may be shown at all.

    It never logs anybody in, and it says "no" whenever the question names no object, so it
    can never give anybody a global permission over everybody.

    The Django admin does not call this backend: PersonAdmin asks get_access_to_person
    directly. The backend is here so that other code can use Django's usual ``has_perm``.
    """

    def has_perm(self, user_obj: Any, perm: str, obj: Any = None) -> bool:
        app_label, _, codename = perm.partition(".")
        access_property = _ACCESS_PROPERTY_BY_PERMISSION.get(codename)
        if app_label != APP_LABEL or access_property is None:
            return False
        if not isinstance(obj, Person):
            # Asking whether a user holds a ScopedPersonPermission on a PeopleFilter is a
            # sensible question, such as has_perm("underground_crm.full_reading",
            # lives_in_brunswick). It is answered by guardian.backends.ObjectPermissionBackend,
            # the backend listed just before this one, which reads the grants that were stored
            # with assign_perm. This backend says no to it quietly. Any other object, or none,
            # means that the caller has made a mistake, so it is logged.
            if not isinstance(obj, PeopleFilter):
                logger.warning(
                    "The permission %s was checked against %s, but it only applies to a Person "
                    "or a PeopleFilter.",
                    perm,
                    "no object" if obj is None else f"an object of type {type(obj).__name__}",
                )
            return False
        return getattr(get_access_to_person(user_obj, obj), access_property)
