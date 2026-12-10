"""
Make sure that every page's author, if still an active member, can edit that page in the
Wagtail CMS.

The command visits every page of a type with an ``author`` field (``BlogPost`` and its
subclasses at present). It skips pages without an author and pages whose author has no
active membership (current and approved; see ``MembershipQuerySet.active``). Then it
checks whether the author can already edit the page in the CMS. They can if they are a
superuser, or if they may access the CMS and also hold Wagtail's "change" permission on
the page or an ancestor of it. Holding "add" there while owning the page counts too.

If the author cannot already edit the page, they are added to a page-editing group: a
group that grants CMS access and the "change" permission on that one page, and nothing
else. A group of that shape is reused if one already exists for the page, so running the
command again changes nothing. No group gets publication rights, so authors still submit
their changes for moderation.

The command only ever grants permissions. It never takes a group away from an author
whose membership has lapsed.

The groups and page permissions created here keep the integer primary keys of Django's
``Group`` and Wagtail's ``GroupPagePermission`` rather than the UUIDs used elsewhere in
this library. That is deliberate. Each federated instance inevitably enforces its own
permissions, deciding for itself who may edit what, so permission records are never
merged between instances and never need to be migrated from one to another. The UUID
convention exists to let records be merged without primary-key collisions, so it does not
apply to them.

Usage:
    python manage.py grant_permissions_to_authors
    python manage.py grant_permissions_to_authors --dry-run
    python manage.py grant_permissions_to_authors --verbosity 2
"""

import dataclasses
import uuid

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import (
    AbstractBaseUser,
    Group,
    Permission,
)
from django.core.exceptions import FieldDoesNotExist
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import (
    Count,
    Q,
)
from django.utils.translation import gettext as _
from wagtail.models import (
    GroupPagePermission,
    Page,
    get_default_page_content_type,
)

from underground_crm.models.membership import Membership

AUTHOR_FIELD_NAME = "author"
CMS_ACCESS_PERMISSION = "wagtailadmin.access_admin"
GROUP_NAME_MAX_LENGTH: int = Group._meta.get_field("name").max_length


@dataclasses.dataclass
class AuthorPermissionReport:
    """This records what the command did, or would have done, with each page that has an author."""

    already_editable: list[Page] = dataclasses.field(default_factory=list)
    without_active_membership: list[Page] = dataclasses.field(default_factory=list)
    granted_through_existing_group: list[Page] = dataclasses.field(default_factory=list)
    granted_through_new_group: list[Page] = dataclasses.field(default_factory=list)
    # A group already has the name a new page-editing group would take, but grants
    # something other than editing the page, so it is neither reused nor replaced.
    blocked_by_group_name: list[Page] = dataclasses.field(default_factory=list)


def get_models_having_authors() -> list[type[Page]]:
    """
    Return the page models on whose own table an ``author`` field linking to a person is
    declared. A subclass inherits the field rather than models_having_authors it, and its pages are
    already rows of the declaring model, so querying the declaring models alone visits
    every authored page exactly once.
    """
    User = get_user_model()
    models_having_authors: list[type[Page]] = []
    for model in apps.get_models():
        if not issubclass(model, Page):
            continue
        try:
            field = model._meta.get_field(AUTHOR_FIELD_NAME)
        except FieldDoesNotExist:
            continue
        if field.related_model is not User or field.model in models_having_authors:
            continue
        models_having_authors.append(field.model)
    return models_having_authors


def _get_cms_access_permission() -> Permission:
    app_label, codename = CMS_ACCESS_PERMISSION.split(".")
    return Permission.objects.get(content_type__app_label=app_label, codename=codename)


def _get_change_page_permission() -> Permission:
    return Permission.objects.get(
        content_type=get_default_page_content_type(), codename="change_page"
    )


def can_edit_in_cms(author: AbstractBaseUser, page: Page) -> bool:
    """
    Return whether the author can open the page in the CMS editor and save changes to it.
    Wagtail's own ``PagePermissionTester.can_edit`` also says yes to whoever happens to
    be the reviewer of the page's current moderation task, which is temporary access, so
    that clause is left out here.
    """
    if not author.has_perm(CMS_ACCESS_PERMISSION):
        return False
    if author.is_superuser:
        return True
    actions = page.permissions_for_user(author).permissions
    return "change" in actions or ("add" in actions and page.owner_id == author.pk)


def find_page_editing_group(page: Page) -> Group | None:
    """
    Find a group that grants CMS access and the "change" permission on this page and nothing
    else, such as one that this command created earlier. A group that grants more (other
    pages, publication, model permissions) belongs to somebody's broader arrangement and
    is never handed out here.
    """
    cms_access = _get_cms_access_permission()
    return (
        Group.objects.annotate(
            page_permission_count=Count("page_permissions", distinct=True),
            model_permission_count=Count("permissions", distinct=True),
            cms_access_count=Count("permissions", filter=Q(permissions=cms_access), distinct=True),
        )
        .filter(
            page_permission_count=1,
            model_permission_count=1,
            cms_access_count=1,
            page_permissions__page=page,
            page_permissions__permission=_get_change_page_permission(),
        )
        .order_by("name")
        .first()
    )


def build_page_editing_group_name(page: Page) -> str:
    """
    Build the name for a new page-editing group. Group names must be unique, so the page's ID
    is included in case two pages share a title, and the title is shortened if necessary
    to fit the name field.
    """
    prefix = _("Editors of page %(page_id)s: ") % {"page_id": page.pk}
    return prefix + page.title[: GROUP_NAME_MAX_LENGTH - len(prefix)]


def create_page_editing_group(page: Page) -> Group | None:
    """Create a group granting CMS access and the "change" permission on this page only.
    Returns None if another group already holds the name the new group would take."""
    name = build_page_editing_group_name(page)
    if Group.objects.filter(name=name).exists():
        return None
    group = Group.objects.create(name=name)
    group.permissions.add(_get_cms_access_permission())
    GroupPagePermission.objects.create(
        group=group, page=page, permission=_get_change_page_permission()
    )
    return group


def grant_permissions_to_authors() -> AuthorPermissionReport:
    """Make sure that each page's author, if still an active member, can edit the page."""
    report = AuthorPermissionReport()
    active_member_ids: set[uuid.UUID] = set(
        Membership.objects.active().values_list("person_id", flat=True)
    )
    for model in get_models_having_authors():
        authored_pages = (
            model.objects.filter(**{f"{AUTHOR_FIELD_NAME}__isnull": False})
            .select_related(AUTHOR_FIELD_NAME)
            .order_by("path")
        )
        for page in authored_pages:
            author = getattr(page, AUTHOR_FIELD_NAME)
            if author.pk not in active_member_ids:
                report.without_active_membership.append(page)
            elif can_edit_in_cms(author, page):
                report.already_editable.append(page)
            elif group := find_page_editing_group(page):
                author.groups.add(group)
                report.granted_through_existing_group.append(page)
            elif group := create_page_editing_group(page):
                author.groups.add(group)
                report.granted_through_new_group.append(page)
            else:
                report.blocked_by_group_name.append(page)
    return report


class Command(BaseCommand):
    help = (
        "Make sure that every page's author, if still an active member, can edit that "
        "page in the CMS, adding them to a page-editing group if necessary."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be granted, then roll back every change.",
        )

    def handle(self, *args, dry_run: bool = False, verbosity: int = 1, **options) -> None:
        with transaction.atomic():
            report = grant_permissions_to_authors()
            if dry_run:
                transaction.set_rollback(True)

        if verbosity >= 2:
            self._list_pages(_("Already editable by their author"), report.already_editable)
            self._list_pages(
                _("Skipped: the author has no active membership"),
                report.without_active_membership,
            )
            self._list_pages(
                _("Author added to an existing page-editing group"),
                report.granted_through_existing_group,
            )
            self._list_pages(
                _("Author added to a new page-editing group"),
                report.granted_through_new_group,
            )
        for page in report.blocked_by_group_name:
            self.stderr.write(
                self.style.WARNING(
                    _(
                        'Could not create a page-editing group for "%(title)s" (page '
                        '%(page_id)s): a group named "%(name)s" already exists but grants '
                        "more than editing this page."
                    )
                    % {
                        "title": page.title,
                        "page_id": page.pk,
                        "name": build_page_editing_group_name(page),
                    }
                )
            )

        summary = _(
            "Pages already editable by their author: %(already)d. "
            "Pages granted through existing groups: %(existing)d. "
            "Pages granted through new groups: %(new)d. "
            "Pages skipped because the author has no active membership: %(lapsed)d. "
            "Pages blocked because the group name is already taken: %(blocked)d."
        ) % {
            "already": len(report.already_editable),
            "existing": len(report.granted_through_existing_group),
            "new": len(report.granted_through_new_group),
            "lapsed": len(report.without_active_membership),
            "blocked": len(report.blocked_by_group_name),
        }
        if dry_run:
            summary = _("This was a dry run, so nothing was saved: %(summary)s") % {
                "summary": summary
            }
        self.stdout.write(self.style.SUCCESS(summary))

    def _list_pages(self, heading: str, pages: list[Page]) -> None:
        if not pages:
            return
        self.stdout.write(heading + ":")
        for page in pages:
            self.stdout.write(f"  {page.pk}: {page.title}")
