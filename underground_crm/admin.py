import json

from django import forms
from django.conf import settings
from django.contrib import admin
from django.contrib.admin import helpers
from django.contrib.admin.utils import flatten_fieldsets
from django.contrib.admin.widgets import RelatedFieldWidgetWrapper
from django.contrib.auth.admin import (
    GroupAdmin,
    UserAdmin,
)
from django.contrib.auth.models import (
    Group,
    Permission,
)
from django.core.exceptions import PermissionDenied
from django.db.models import (
    Exists,
    Max,
    OuterRef,
    QuerySet,
)
from django.template.response import TemplateResponse
from django.urls import (
    path,
    reverse,
)
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from guardian.admin import GuardedModelAdminMixin
from guardian.shortcuts import get_objects_for_user
from simple_history.admin import SimpleHistoryAdmin

from . import people_permissions
from .forms.auth import PersonPasswordChangeForm
from .forms.person_filter import (
    PeopleFilterAdminForm,
    QueryBuilderWidget,
    build_query_builder_widget,
)
from .maps import (
    build_map_data,
    tile_layer_payload,
)
from .models import (
    Address,
    Donation,
    Engagement,
    FormSubmission,
    Interaction,
    Membership,
    MembershipType,
    PeopleFilter,
    PeopleFilterGroupPermission,
    Person,
    PersonNote,
    SubmittedField,
    Tag,
)
from .models.person import (
    PersonGroup,
    PersonPermission,
    PersonTag,
)

PERMISSION_TO_VIEW_EVERY_PERSON = "underground_crm.view_person"
PERMISSION_TO_CHANGE_EVERY_PERSON = "underground_crm.change_person"


def can_read_every_person(request) -> bool:
    """Return whether the user reads every person through Django's ordinary permissions, as
    opposed to reading only the people their filter grants cover."""
    return request.user.has_perm(PERMISSION_TO_VIEW_EVERY_PERSON) or request.user.has_perm(
        PERMISSION_TO_CHANGE_EVERY_PERSON
    )


def can_write_every_person(request) -> bool:
    return request.user.has_perm(PERMISSION_TO_CHANGE_EVERY_PERSON)


def get_scoped_permissions():
    """Return Django's record of each ScopedPersonPermission, which is only ever granted on a filter
    with django-guardian. These are left out of the ordinary permission boxes, where ticking
    one would grant it over every filter at once."""
    return Permission.objects.filter(
        content_type__app_label=PeopleFilter._meta.app_label,
        content_type__model=PeopleFilter._meta.model_name,
        codename__in=list(people_permissions.ScopedPersonPermission),
    )


def get_assignable_permissions():
    # Permission.__str__ reads content_type, which the widget resolves for every choice;
    # select_related avoids one query per distinct content type, as in GroupAdmin.
    return Permission.objects.exclude(pk__in=get_scoped_permissions()).select_related(
        "content_type"
    )


class ScopedInlineMixin:
    """
    This lets a user's filter grants open an inline on a person's page, in addition to
    the inline model's ordinary Django permissions. Each attribute names the PersonAccess
    property required, or None when filter grants never allow the action.
    """

    access_required_to_view: str | None = "can_read_fully"
    access_required_to_add: str | None = None
    _parent_person: Person | None = None

    def get_formset(self, request, obj=None, **kwargs):
        # Django's get_queryset asks has_view_permission without naming the person, and empties
        # the list when refused. An inline instance serves one person's page for one request,
        # and its formset is made before its queryset, so the person is remembered here.
        self._parent_person = obj
        return super().get_formset(request, obj, **kwargs)

    @staticmethod
    def _is_granted_access(request, obj, requirement: str | None) -> bool:
        if requirement is None or not isinstance(obj, Person):
            return False
        return getattr(people_permissions.get_access_to_person(request.user, obj), requirement)

    def has_view_permission(self, request, obj=None):
        return super().has_view_permission(request, obj) or self._is_granted_access(
            request, obj or self._parent_person, self.access_required_to_view
        )

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) or self._is_granted_access(
            request, obj, self.access_required_to_add
        )


class SavedFilterListFilter(admin.SimpleListFilter):
    """
    Populates the Person changelist sidebar with all saved PeopleFilters.
    Selecting one applies its stored criteria to the queryset.
    """

    title = "Saved filter"
    parameter_name = "saved_filter"

    def lookups(self, request, model_admin):
        return PeopleFilter.objects.values_list("id", "name")

    def queryset(self, request, queryset):
        if not self.value():
            return queryset
        try:
            pf = PeopleFilter.objects.get(pk=self.value())
        except PeopleFilter.DoesNotExist:
            return queryset
        return pf.apply(queryset)


class HasMembershipListFilter(admin.SimpleListFilter):
    """Narrows the Person changelist to people with, or without, any membership."""

    title = _("has membership")
    parameter_name = "has_membership"

    def lookups(self, request, model_admin):
        return [("yes", _("Yes")), ("no", _("No"))]

    def queryset(self, request, queryset):
        has_membership = Exists(Membership.objects.filter(person=OuterRef("pk")))
        if self.value() == "yes":
            return queryset.filter(has_membership)
        if self.value() == "no":
            return queryset.filter(~has_membership)
        return queryset


# Minimal reading is enough to see a person's tags ✅.
class PersonTagInline(ScopedInlineMixin, admin.TabularInline):
    access_required_to_view = "can_read_minimally"
    model = PersonTag
    extra = 1
    fields = ["tag"]
    # Without this, the tag widget renders as a plain <select> and Django
    # re-evaluates the entire unfiltered Tag queryset for every inline row.
    autocomplete_fields = ["tag"]

    def get_queryset(self, request):
        # ItemBase.__str__ (django-taggit) reads both content_object and tag,
        # and the tabular inline template renders that per row.
        return super().get_queryset(request).select_related("content_object", "tag")


class PersonGroupInline(admin.TabularInline):
    model = PersonGroup
    extra = 1
    fields = ["group"]


class PersonPermissionInline(admin.TabularInline):
    model = PersonPermission
    # These permissions apply to everybody, unlike those granted on a PeopleFilter.
    verbose_name = _("global person permission")
    verbose_name_plural = _("global person permissions")
    extra = 1
    fields = ["permission"]

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "permission":
            kwargs["queryset"] = get_assignable_permissions()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class ExistingAuthorFormMixin:
    """Disables modification of the attributed author."""

    author_field = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The models' id has a default, so instance.pk is set on a new record too.
        if not self.instance._state.adding and self.author_field in self.fields:
            # A disabled field is still validated against its queryset, so the
            # queryset has to contain the existing author. Without this a record
            # written by someone else would lose its author on save.
            field = self.fields[self.author_field]
            field.queryset = Person.objects.filter(
                pk=getattr(self.instance, f"{self.author_field}_id")
            )
            field.disabled = True


class PersonNoteAuthorForm(ExistingAuthorFormMixin, forms.ModelForm):
    author_field = "created_by"

    class Meta:
        model = PersonNote
        fields = ["created_by"]


class InteractionAuthorForm(ExistingAuthorFormMixin, forms.ModelForm):
    author_field = "author"

    class Meta:
        model = Interaction
        fields = ["author"]


class CurrentUserAuthorMixin:
    """Offers only the current user as the author of a new record."""

    author_field = None

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == self.author_field:
            kwargs["queryset"] = Person.objects.filter(pk=request.user.pk)
            kwargs["initial"] = request.user.pk
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class PersonNoteInline(ScopedInlineMixin, CurrentUserAuthorMixin, admin.TabularInline):
    # Minimal reading is enough to read the notes, but not to add one ✅.
    access_required_to_view = "can_read_notes"
    access_required_to_add = "can_write_notes"
    form = PersonNoteAuthorForm
    author_field = "created_by"
    model = PersonNote
    fk_name = "person"
    extra = 1
    fields = ["text", "created_by", "created_at"]
    readonly_fields = ["created_at"]

    def get_queryset(self, request):
        # PersonNote.__str__ reads self.person, which the tabular inline
        # template renders per row; select_related avoids one query per note.
        return super().get_queryset(request).select_related("person", "created_by")


class InteractionInline(ScopedInlineMixin, CurrentUserAuthorMixin, admin.TabularInline):
    access_required_to_add = "can_write_interactions"
    form = InteractionAuthorForm
    author_field = "author"
    model = Interaction
    fk_name = "person"
    extra = 0
    fields = ["method", "status", "author", "note", "created_at"]
    readonly_fields = ["created_at"]

    def get_queryset(self, request):
        # Interaction.__str__ reads self.person, which the tabular inline
        # template renders per row; select_related avoids one query per interaction.
        return super().get_queryset(request).select_related("person", "author")


# Minimal reading is enough to see a person's memberships ✅.
class MembershipInline(ScopedInlineMixin, admin.TabularInline):
    access_required_to_view = "can_read_minimally"
    model = Membership
    extra = 0
    fields = ["type", "started_at", "expires_on", "suspended_at", "is_approved"]
    # MembershipTypeAdmin declares search_fields, so the type can use the
    # autocomplete widget rather than a <select> evaluated for every row.
    autocomplete_fields = ["type"]

    def get_queryset(self, request):
        # Membership.__str__ reads both person and type, which the tabular
        # inline template renders per row; select_related avoids two queries
        # per membership.
        return super().get_queryset(request).select_related("person", "type")


@admin.register(Person)
class PersonAdmin(SimpleHistoryAdmin, UserAdmin):
    change_password_form = PersonPasswordChangeForm
    ordering = ["email"]
    list_display = [
        "partial_email",
        "first_name",
        "last_name",
        "is_supporter",
        "is_donor",
        "last_interaction",
        "created_at",
    ]
    list_display_links = ["partial_email"]
    list_filter = [
        SavedFilterListFilter,
        HasMembershipListFilter,
        "is_supporter",
        "is_donor",
        "email_opt_in",
        "is_staff",
        "is_active",
        "is_prospect",
        "is_deceased",
    ]
    search_fields = ["email", "first_name", "last_name"]
    readonly_fields = ["created_at", "updated_at", "profile_picture"]
    filter_horizontal = ()
    # Without this, the recruiter/point_person widgets render as plain <select>
    # elements and Django populates them by evaluating the entire unfiltered
    # Person queryset — one full table scan per field on every change-form load.
    autocomplete_fields = ["recruiter", "point_person"]
    inlines = [
        PersonTagInline,
        PersonGroupInline,
        PersonPermissionInline,
        MembershipInline,
        PersonNoteInline,
        InteractionInline,
    ]

    fieldsets = (
        (None, {"fields": ("email", "password")}),
        (
            _("Name"),
            {
                "fields": (
                    "prefix",
                    "first_name",
                    "middle_name",
                    "last_name",
                    "suffix",
                    "legal_name",
                    "preferred_name",
                )
            },
        ),
        (_("Membership"), {"fields": ("membership_number",)}),
        (
            _("Contact"),
            {
                "fields": (
                    "phone_number",
                    "mobile_number",
                    "mobile_opt_in",
                    "is_mobile_bad",
                    "work_phone_number",
                    "twitter_login",
                    "facebook_username",
                    "website",
                )
            },
        ),
        (_("Address"), {"fields": ("submitted_address",)}),
        (
            _("Biographical"),
            {"fields": ("bio", "description", "date_of_birth", "gender", "profile_picture")},
        ),
        (
            _("Engagement"),
            {
                "fields": (
                    "email_opt_in",
                    "email_is_bad",
                    "unsubscribed_at",
                    "is_supporter",
                    "support_level",
                    "inferred_support_level",
                    "priority_level",
                    "is_prospect",
                    "is_deceased",
                )
            },
        ),
        (
            _("Preferences"),
            {
                "fields": (
                    "do_not_call",
                    "do_not_contact",
                    "is_profile_published",
                    "activity_is_private",
                )
            },
        ),
        (
            _("Donations"),
            {
                "fields": (
                    "is_donor",
                    "is_fundraiser",
                    "donations_count",
                    "donations_amount",
                    "first_donated_at",
                    "last_donated_at",
                )
            },
        ),
        (
            _("Electoral"),
            {
                "fields": (
                    "federal_district",
                    "state_upper_district",
                    "state_lower_district",
                    "council_district",
                    "ward",
                )
            },
        ),
        (_("Relationships"), {"fields": ("recruiter", "point_person")}),
        (_("Migration"), {"fields": ("legacy_id",)}),
        (
            _("System"),
            {
                "fields": (
                    "is_staff",
                    "is_admin",
                    "is_active",
                    "is_superuser",
                    "has_html_permission",
                )
            },
        ),
        (_("Timing"), {"fields": ("created_at", "updated_at")}),
    )

    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "first_name", "last_name", "password1", "password2"),
            },
        ),
    )

    # These fields are shown to somebody allowed only minimal reading of a person. Every field
    # in people_permissions.MINIMAL_PERSON_READING_FIELDS appears here exactly once ✅.
    minimal_fieldsets = (
        (None, {"fields": ("id", "partial_email")}),
        (
            _("Name"),
            {
                "fields": (
                    "prefix",
                    "first_name",
                    "middle_name",
                    "last_name",
                    "suffix",
                    "legal_name",
                    "preferred_name",
                )
            },
        ),
        (
            _("Contact"),
            {
                "fields": (
                    "email_is_bad",
                    "phone_number",
                    "mobile_number",
                    "mobile_opt_in",
                    "is_mobile_bad",
                    "work_phone_number",
                    "twitter_login",
                    "facebook_username",
                    "website",
                )
            },
        ),
        (_("Biographical"), {"fields": ("age", "neighborhood")}),
        (_("Preferences"), {"fields": ("do_not_call", "do_not_contact")}),
    )

    # The changelist of somebody who reads people only through filter grants shows minimal
    # fields alone, since its rows can include people they may only read minimally.
    minimal_list_display = ["partial_email", "first_name", "last_name", "neighborhood"]
    minimal_search_fields = ["first_name", "last_name", "preferred_name"]
    minimal_ordering = ["last_name", "first_name"]

    # Sections never shown to somebody reading through filter grants. The relationships
    # name other people, who may lie outside the reader's grants.
    sections_withheld_from_scoped_readers = (_("Relationships"),)

    def get_queryset(self, request):
        # select_related cannot follow a reverse foreign key, so the most recent
        # Interaction is aggregated in the same query rather than fetched per row.
        queryset = (
            super()
            .get_queryset(request)
            .annotate(last_interaction_at=Max("interactions__created_at"))
        )
        if not can_read_every_person(request):
            queryset = queryset.filter(
                pk__in=people_permissions.get_people_readable_by_user(request.user).values("pk")
            ).select_related(
                # Person.neighborhood, shown in the minimal changelist, falls back through
                # these addresses in turn; selecting them saves four queries per row.
                "home_address",
                "registered_address",
                "billing_address",
                "mailing_address",
            )
        return queryset

    # ------------------------------------------------------------------
    # Permissions granted through PeopleFilters (people_permissions.py)
    # ------------------------------------------------------------------

    def _get_access(self, request, obj) -> people_permissions.PersonAccess:
        if obj is None:
            return people_permissions.NO_ACCESS
        return people_permissions.get_access_to_person(request.user, obj)

    def has_module_permission(self, request):
        return super().has_module_permission(request) or people_permissions.has_any_grant(
            request.user
        )

    def has_view_permission(self, request, obj=None):
        if super().has_view_permission(request, obj):
            return True
        if obj is None:
            return people_permissions.has_any_grant(request.user)
        return self._get_access(request, obj).can_read_minimally

    def has_change_permission(self, request, obj=None):
        if super().has_change_permission(request, obj):
            return True
        if obj is None:
            return people_permissions.has_any_writing_grant(request.user)
        # Adding a note or an interaction needs the change form, to save its inline, but
        # get_readonly_fields leaves every field of the person itself read-only.
        return self._get_access(request, obj).can_write_notes

    def has_view_history_or_change_history_permission(self, request, obj=None):
        # SimpleHistoryAdmin guards its history pages with this check, which otherwise
        # falls back to has_view_permission and so would admit readers through filters.
        return can_read_every_person(
            request
        ) and super().has_view_history_or_change_history_permission(request, obj)

    def has_view_history_permission(self, request, obj=None):
        # The history shows every past value of every field, so it is for global readers.
        return can_read_every_person(request) and super().has_view_history_permission(request, obj)

    def has_change_history_permission(self, request, obj=None):
        # Reverting to a past version could restore any field, protected ones included.
        return can_write_every_person(request) and super().has_change_history_permission(
            request, obj
        )

    def user_change_password(self, request, id, form_url=""):  # pylint: disable=redefined-builtin
        if not can_write_every_person(request):
            raise PermissionDenied
        return super().user_change_password(request, id, form_url)

    def get_list_display(self, request):
        if can_read_every_person(request):
            return super().get_list_display(request)
        return self.minimal_list_display

    def get_list_display_links(self, request, list_display):
        if can_read_every_person(request):
            return super().get_list_display_links(request, list_display)
        return ["partial_email"]

    def get_list_filter(self, request):
        # Narrowing the list by a withheld field would reveal that field's value.
        if can_read_every_person(request):
            return super().get_list_filter(request)
        return []

    def get_search_fields(self, request):
        if can_read_every_person(request):
            return super().get_search_fields(request)
        return self.minimal_search_fields

    def get_ordering(self, request):
        if can_read_every_person(request):
            return super().get_ordering(request)
        return self.minimal_ordering

    def get_search_results(self, request, queryset, search_term):
        # The recruiter and point-person widgets search people through this admin. Somebody
        # reading through filter grants is never shown those widgets, so the endpoint behind
        # them answers them with nobody.
        is_autocomplete = getattr(request.resolver_match, "url_name", None) == "autocomplete"
        if is_autocomplete and not can_read_every_person(request):
            return queryset.none(), False
        return super().get_search_results(request, queryset, search_term)

    def get_fieldsets(self, request, obj=None):
        if obj is None or can_read_every_person(request):
            return super().get_fieldsets(request, obj)
        if not self._get_access(request, obj).can_read_fully:
            return self.minimal_fieldsets
        # Full reading through a filter grant shows every section, except for the withheld
        # ones and the password hash.
        fieldsets = []
        for name, options in super().get_fieldsets(request, obj):
            if name in self.sections_withheld_from_scoped_readers:
                continue
            fields = tuple(field for field in options["fields"] if field != "password")
            if fields:
                fieldsets.append((name, {**options, "fields": fields}))
        return fieldsets

    def get_readonly_fields(self, request, obj=None):
        readonly = list(super().get_readonly_fields(request, obj))
        if not request.user.is_admin:
            readonly.append("has_html_permission")
        if not request.user.is_superuser:
            readonly.extend(people_permissions.SUPERUSER_ONLY_FIELDS)
        readonly.extend(people_permissions.COMPUTED_MINIMAL_FIELDS)
        if obj is not None and not can_write_every_person(request):
            if self._get_access(request, obj).can_write_fully:
                readonly.extend(people_permissions.SCOPED_PROTECTED_FIELDS)
            else:
                readonly.extend(flatten_fieldsets(self.get_fieldsets(request, obj)))
        return list(dict.fromkeys(readonly))

    def get_inlines(self, request, obj):
        if obj is None or can_read_every_person(request):
            return super().get_inlines(request, obj)
        access = self._get_access(request, obj)
        if access.can_read_fully:
            # Groups and permissions stay with global administrators.
            return [PersonTagInline, MembershipInline, PersonNoteInline, InteractionInline]
        inlines = []
        if access.can_read_minimally:
            inlines.extend([PersonTagInline, MembershipInline])
        if access.can_read_notes:
            inlines.append(PersonNoteInline)
        if access.can_write_interactions:
            inlines.append(InteractionInline)
        return inlines

    @admin.display(description=_("Last interaction"), ordering="last_interaction_at")
    def last_interaction(self, obj: Person):
        return obj.last_interaction_at

    @admin.display(description=_("Email"), ordering="email")
    def partial_email(self, obj: Person) -> str:
        return obj.partial_email_address

    @admin.display(description=_("Profile picture"))
    def profile_picture(self, obj: Person) -> str:
        if not obj.profile_picture_file:
            return "-"
        # onerror hides the image if its file has gone missing from the media
        # storage, rather than showing a broken-image icon.
        return format_html(
            '<img src="{}" alt="{}" loading="lazy" '
            "onerror=\"this.style.display='none'\" "
            'style="max-width: 120px; max-height: 120px; border-radius: 4px;">',
            obj.profile_picture_file.url,
            _("Profile picture"),
        )

    def action_checkbox(self, obj: Person):
        # The base implementation puts str(obj) — the full, unmasked email address
        # — in the checkbox's aria-label. Rebuild it with the masked address so the
        # full address never reaches the page, matching the "Email" column above.
        label = (
            f"{obj.full_name} ({obj.partial_email_address})"
            if obj.full_name
            else obj.partial_email_address
        )
        attrs = {
            "class": "action-select",
            "aria-label": format_html(_("Select this object for an action - {}"), label),
        }
        checkbox = forms.CheckboxInput(attrs, lambda value: False)
        return checkbox.render(helpers.ACTION_CHECKBOX_NAME, str(obj.pk))

    @admin.display(description=_("Age"))
    def age(self, obj: Person) -> int | None:
        return obj.age

    @admin.display(description=_("Neighborhood"))
    def neighborhood(self, obj: Person) -> str | None:
        return obj.neighborhood

    def save_model(self, request, obj, form, change):
        if (
            change
            and not can_write_every_person(request)
            and not self._get_access(request, obj).can_write_fully
        ):
            # Only the inlines were editable, and save_related saves that. Saving
            # the person would record a change that nobody made.
            return
        # The form's read-only fields are not protection enough: reverting to a historical
        # version of a person restores all of its fields, whichever the form offers.
        protected_fields: list[str] = []
        if not request.user.is_admin:
            protected_fields.append("has_html_permission")
        if not request.user.is_superuser:
            protected_fields.extend(people_permissions.SUPERUSER_ONLY_FIELDS)
        if protected_fields:
            original = Person.objects.get(pk=obj.pk) if change else None
            for field in protected_fields:
                setattr(obj, field, getattr(original, field) if original else False)
        super().save_model(request, obj, form, change)


@admin.register(Tag)
class TagAdmin(admin.ModelAdmin):
    list_display = ["name", "is_protected"]
    list_filter = ["is_protected"]
    search_fields = ["name"]
    # slug is auto-generated from name (see taggit.models.TagBase.save); it isn't
    # meant to be hand-edited.
    exclude = ["slug"]

    def has_delete_permission(self, request, obj=None):
        # The pre_delete signal (signals.py) is the actual enforcement — this just
        # hides the delete button/bulk action for protected tags instead of letting
        # staff hit the PermissionDenied error after the fact.
        if obj is not None and obj.is_protected:
            return False
        return super().has_delete_permission(request, obj)


class SubmittedFieldInline(admin.TabularInline):
    model = SubmittedField
    extra = 0
    fields = ["label", "name", "block_id", "has_value", "value"]
    readonly_fields = ["label", "name", "block_id"]


@admin.register(FormSubmission)
class FormSubmissionAdmin(admin.ModelAdmin):
    list_display = [
        "__str__",
        "is_authenticated",
        "person",
        "email_address",
        "page",
        "submission_time",
    ]
    list_filter = ["is_authenticated", "page"]
    search_fields = ["person__email", "person__first_name", "person__last_name", "email_address"]
    readonly_fields = ["submission_time"]
    inlines = [SubmittedFieldInline]

    def get_queryset(self, request):
        # person and page are rendered directly in list_display for every row.
        return super().get_queryset(request).select_related("person", "page")


@admin.register(Address)
class AddressAdmin(admin.ModelAdmin):
    list_display = ["line1", "city", "state", "country_code"]
    search_fields = ["line1", "city", "state", "postcode"]


@admin.register(Engagement)
class EngagementAdmin(admin.ModelAdmin):
    list_display = ["person", "action_type", "page_title", "created_at"]
    list_filter = ["action_type"]
    search_fields = ["person__email", "person__first_name", "person__last_name", "page_title"]
    readonly_fields = ["created_at"]


@admin.register(Donation)
class DonationAdmin(admin.ModelAdmin):
    list_display = ["person", "amount", "is_recurring", "donated_at"]
    list_filter = ["is_recurring"]
    search_fields = [
        "person__email",
        "person__first_name",
        "person__last_name",
        "stripe_payment_id",
    ]
    readonly_fields = ["donated_at"]


@admin.register(MembershipType)
class MembershipTypeAdmin(admin.ModelAdmin):
    search_fields = ["name"]


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    list_display = ["person", "type", "started_at", "expires_on", "suspended_at", "is_approved"]
    list_filter = ["type", "is_approved"]
    search_fields = ["person__email", "person__first_name", "person__last_name"]


@admin.register(PersonNote)
class PersonNoteAdmin(CurrentUserAuthorMixin, admin.ModelAdmin):
    form = PersonNoteAuthorForm
    author_field = "created_by"
    list_display = ["person", "created_by", "created_at"]
    search_fields = ["person__email", "person__first_name", "person__last_name", "text"]
    readonly_fields = ["created_at", "updated_at"]


@admin.register(Interaction)
class InteractionAdmin(CurrentUserAuthorMixin, admin.ModelAdmin):
    form = InteractionAuthorForm
    author_field = "author"
    list_display = ["person", "method", "author", "status", "created_at"]
    list_filter = ["method", "status"]
    search_fields = ["person__email", "person__first_name", "person__last_name", "note"]
    readonly_fields = ["created_at"]


class GroupSelectionForm(forms.Form):
    """This chooses a group from a menu, where guardian's own form asks for its name to be typed."""

    group = forms.ModelChoiceField(queryset=Group.objects.order_by("name"), label=_("Group"))


class SuperuserGuardedModelAdminMixin(GuardedModelAdminMixin):
    """
    This opens django-guardian's "Object permissions" pages to superusers alone. A grant on a
    PeopleFilter gives reading or writing over people, so whoever could grant one could
    give themselves access to anybody; guardian's own mixin would admit anyone allowed to
    change filters.
    """

    def obj_perms_manage_view(self, request, object_pk):
        if not request.user.is_superuser:
            raise PermissionDenied
        return super().obj_perms_manage_view(request, object_pk)

    def obj_perms_manage_user_view(self, request, object_pk, user_id):
        if not request.user.is_superuser:
            raise PermissionDenied
        return super().obj_perms_manage_user_view(request, object_pk, user_id)

    def obj_perms_manage_group_view(self, request, object_pk, group_id):
        if not request.user.is_superuser:
            raise PermissionDenied
        return super().obj_perms_manage_group_view(request, object_pk, group_id)

    def get_obj_perms_group_select_form(self, request):
        admin_site = self.admin_site
        # The "+" button beside the menu opens a popup for adding a group, as on Django's own
        # change forms, and selects the new group once it is saved.
        group_relation = PeopleFilterGroupPermission._meta.get_field("group").remote_field
        can_add_group = admin_site.is_registered(Group) and admin_site.get_model_admin(
            Group
        ).has_add_permission(request)

        class GroupSelectionFormWithAddButton(GroupSelectionForm):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                field = self.fields["group"]
                field.widget = RelatedFieldWidgetWrapper(
                    field.widget, group_relation, admin_site, can_add_related=can_add_group
                )

        return GroupSelectionFormWithAddButton


@admin.register(PeopleFilter)
class PeopleFilterAdmin(SuperuserGuardedModelAdminMixin, admin.ModelAdmin):
    form = PeopleFilterAdminForm
    list_display = ["name", "description", "evaluation_link", "map_link"]
    search_fields = ["name", "description"]
    readonly_fields = ["sql", "evaluation_link", "map_link", "readable_criteria"]

    @property
    def media(self):
        # The read-only criteria are drawn by the query builder too, but Django loads a
        # widget's scripts only for fields that can be edited, so they are loaded here.
        return super().media + forms.Media(QueryBuilderWidget.Media)

    @admin.display(description=PeopleFilter._meta.get_field("criteria").verbose_name)
    def readable_criteria(self, obj: PeopleFilter):
        # Only the filters this one embeds are passed in, since the builder needs nothing more
        # to name them, and the viewer may not be allowed to see the others.
        embedded = PeopleFilter.objects.filter(pk__in=obj.get_embedded_filter_ids())
        widget = build_query_builder_widget(embedded, is_read_only=True)
        return widget.render("criteria", json.dumps(obj.criteria))

    def _is_locked_for(self, request, obj) -> bool:
        """Return whether this filter decides somebody's permissions over people, so that only a
        superuser may change or delete it (see people_permissions.get_locked_filter_ids)."""
        return (
            obj is not None
            and not request.user.is_superuser
            and obj.pk in people_permissions.get_locked_filter_ids()
        )

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._is_locked_for(request, obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._is_locked_for(request, obj)

    def get_deleted_objects(self, objs, request):
        # The "Delete selected" action asks has_delete_permission without naming any filter,
        # so locked filters among those selected are refused here, on its confirmation page.
        deleted_objects, model_count, perms_needed, protected = super().get_deleted_objects(
            objs, request
        )
        if not request.user.is_superuser:
            locked = people_permissions.get_locked_filter_ids()
            perms_needed = set(perms_needed) | {
                str(people_filter) for people_filter in objs if people_filter.pk in locked
            }
        return deleted_objects, model_count, perms_needed, protected

    def _get_filters_granted_to(self, request) -> QuerySet[PeopleFilter]:
        """Return the filters on which the user holds any permission of their own, such as
        "Can view People filter" or a ScopedPersonPermission, granted with guardian's "Object
        permissions" page."""
        codenames = [
            f"{people_permissions.APP_LABEL}.{action}_peoplefilter" for action in ("view", "change")
        ] + [
            f"{people_permissions.APP_LABEL}.{p}" for p in people_permissions.ScopedPersonPermission
        ]
        return get_objects_for_user(
            request.user,
            codenames,
            klass=PeopleFilter,
            any_perm=True,
            accept_global_perms=False,
            with_superuser=False,
        )

    def _can_view_every_filter(self, request) -> bool:
        return super().has_view_permission(request)

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if self._can_view_every_filter(request):
            return queryset
        return queryset.filter(pk__in=self._get_filters_granted_to(request).values("pk"))

    def has_module_permission(self, request):
        return super().has_module_permission(request) or (
            request.user.is_staff and self._get_filters_granted_to(request).exists()
        )

    def has_view_permission(self, request, obj=None):
        if super().has_view_permission(request, obj):
            return True
        filters = self._get_filters_granted_to(request)
        if obj is None:
            return filters.exists()
        return filters.filter(pk=obj.pk).exists()

    def _get_people_to_show(self, request, people_filter: PeopleFilter, people):
        """Refuse anybody who may not view this filter, and narrow the people it matches to
        those the user may read."""
        if not self.has_view_permission(request, people_filter):
            raise PermissionDenied
        if can_read_every_person(request):
            return people
        return people.filter(
            pk__in=people_permissions.get_people_readable_by_user(request.user).values("pk")
        )

    def get_fieldsets(self, request, obj=None):
        # Somebody who may not change the filter gets the criteria drawn by the query builder,
        # with every control locked, rather than as raw JSON.
        criteria = "criteria" if self.has_change_permission(request, obj) else "readable_criteria"
        base = [(None, {"fields": ("name", "description", criteria)})]
        if obj is not None:
            base.append((None, {"fields": ("evaluation_link", "map_link")}))
            base.append(("Generated SQL", {"fields": ("sql",)}))
        return base

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "people-filter-evaluation/<uuid:pk>/",
                self.admin_site.admin_view(self.evaluation_view),
                name="underground_crm_peoplefilter_evaluate",
            ),
            path(
                "people-filter-map/<uuid:pk>/",
                self.admin_site.admin_view(self.map_view),
                name="underground_crm_peoplefilter_map",
            ),
        ]
        return custom + urls

    def evaluation_view(self, request, pk):
        from django.shortcuts import get_object_or_404

        people_filter = get_object_or_404(PeopleFilter, pk=pk)
        people = self._get_people_to_show(
            request,
            people_filter,
            people_filter.apply(Person.objects.prefetch_related("tags")).order_by(
                "last_name", "first_name"
            ),
        )
        # Somebody who reads people through filter grants sees only the columns that come
        # from MINIMAL_PERSON_READING_FIELDS (the name, partial email address and age) and the
        # tags, which minimal reading also shows. Each name links to the person's own page,
        # which shows whatever more they may read.
        is_minimal = not can_read_every_person(request)
        show_donations = not is_minimal and "show-donations" in request.GET
        show_engagement = not is_minimal and "show-engagement" in request.GET
        should_display_partial_email = (
            is_minimal or request.GET.get("partial-email-addresses", "true") != "false"
        )
        context = {
            **self.admin_site.each_context(request),
            "people_filter": people_filter,
            "people": people,
            "is_minimal": is_minimal,
            "can_change_filter": self.has_change_permission(request, people_filter),
            "show_donations": show_donations,
            "show_engagement": show_engagement,
            "partial_email_addresses": should_display_partial_email,
            "title": f"Evaluate: {people_filter.name}",
        }
        return TemplateResponse(
            request,
            "admin/underground_crm/peoplefilter/evaluate.html",
            context,
        )

    def map_view(self, request, pk):
        from django.shortcuts import get_object_or_404

        people_filter = get_object_or_404(PeopleFilter, pk=pk)
        # Person.location falls back through the home, registered, billing and mailing
        # addresses in turn, so all four are selected here rather than left to emit a
        # query apiece as the map data is built.
        people = self._get_people_to_show(
            request,
            people_filter,
            people_filter.apply(
                Person.objects.select_related(
                    "home_address",
                    "registered_address",
                    "billing_address",
                    "mailing_address",
                )
            ).order_by("last_name", "first_name"),
        )
        if can_read_every_person(request):
            map_data = build_map_data(people)
        else:
            # Exact coordinates would reveal the street address, which only full reading shows.
            fully_readable_ids = set(
                people_permissions.get_people_covered_by_permission(
                    request.user, people_permissions.ScopedPersonPermission.FULL_READING
                ).values_list("pk", flat=True)
            )
            map_data = build_map_data(
                people, may_show_address=lambda person: person.pk in fully_readable_ids
            )
        context = {
            **self.admin_site.each_context(request),
            "people_filter": people_filter,
            "can_change_filter": self.has_change_permission(request, people_filter),
            "map_data": map_data,
            "markers": map_data.as_marker_payload(),
            "leaflet_css_url": settings.LEAFLET_CSS_URL,
            "leaflet_css_integrity": settings.LEAFLET_CSS_INTEGRITY,
            "leaflet_js_url": settings.LEAFLET_JS_URL,
            "leaflet_js_integrity": settings.LEAFLET_JS_INTEGRITY,
            "tile_layers": tile_layer_payload(settings.MAP_TILE_LAYERS),
            "title": _("Map: %(filter_name)s") % {"filter_name": people_filter.name},
        }
        return TemplateResponse(
            request,
            "admin/underground_crm/peoplefilter/map.html",
            context,
        )


admin.site.unregister(Group)


@admin.register(Group)
class GroupWithoutScopedPermissionsAdmin(GroupAdmin):
    """This is Django's Group admin, without the permissions that are only ever granted on a
    PeopleFilter (see get_scoped_permissions)."""

    def formfield_for_manytomany(self, db_field, request=None, **kwargs):
        if db_field.name == "permissions":
            kwargs["queryset"] = get_assignable_permissions()
        return super().formfield_for_manytomany(db_field, request=request, **kwargs)
