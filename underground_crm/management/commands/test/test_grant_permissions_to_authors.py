"""
These tests cover the grant_permissions_to_authors management command, which makes sure that each
page's author, if still an active member, can edit the page in the Wagtail CMS.

Every test reloads the author from the database before asking whether they can edit the
page, because Django and Wagtail cache a user's permissions on the user object, and the
command's grants are made through a different instance of the same person.
"""

import datetime
import io

import django.test
from django.contrib.auth import get_user_model
from django.contrib.auth.models import (
    Group,
    Permission,
)
from django.core.management import call_command
from django.utils import timezone
from django.utils.text import slugify
from wagtail.models import (
    GroupPagePermission,
    Page,
    Site,
    get_default_page_content_type,
)

from underground_crm.management.commands.grant_permissions_to_authors import (
    build_page_editing_group_name,
    can_edit_in_cms,
    grant_permissions_to_authors,
)
from underground_crm.models import (
    BlogPost,
    FeedPage,
)
from underground_crm.models.membership import (
    Membership,
    MembershipType,
)

Person = get_user_model()

COMMAND_NAME = "grant_permissions_to_authors"
MEMBERSHIP_TYPE_NAME = "Full member"
# This is far enough in the future that "still active" is unambiguous, however long the test
# suite takes to run.
FUTURE_EXPIRY = timezone.localdate() + datetime.timedelta(days=365)
# This is far enough in the past that "already expired" is unambiguous.
PAST_EXPIRY = timezone.localdate() - datetime.timedelta(days=30)


def _get_change_page_permission() -> Permission:
    return Permission.objects.get(
        content_type=get_default_page_content_type(), codename="change_page"
    )


def _get_cms_access_permission() -> Permission:
    return Permission.objects.get(content_type__app_label="wagtailadmin", codename="access_admin")


class GrantPermissionsToAuthorsTest(django.test.TestCase):
    def setUp(self) -> None:
        home_page = Site.objects.get(is_default_site=True).root_page
        self.news = FeedPage(title="News", slug="news")
        home_page.add_child(instance=self.news)
        self.membership_type = MembershipType.objects.create(name=MEMBERSHIP_TYPE_NAME)

    def _create_member(
        self, email: str, *, expires_on: datetime.date = FUTURE_EXPIRY, is_approved: bool = True
    ) -> Person:
        person = Person.objects.create_user(email=email, password="correct-horse-battery")
        Membership.objects.create(
            person=person,
            type=self.membership_type,
            started_at=timezone.now() - datetime.timedelta(days=90),
            expires_on=expires_on,
            is_approved=is_approved,
        )
        return person

    def _create_post(self, title: str, author: Person | None) -> BlogPost:
        post = BlogPost(title=title, slug=slugify(title), author=author)
        self.news.add_child(instance=post)
        return post

    def _can_edit(self, person: Person, page: Page) -> bool:
        return can_edit_in_cms(Person.objects.get(pk=person.pk), page)

    def test_an_active_member_is_given_a_group_for_editing_their_post(self) -> None:
        author = self._create_member("ngaio.walker@example.com")
        post = self._create_post("Why we oppose the toll road", author)
        self.assertFalse(
            self._can_edit(author, post),
            "A newly signed-up member has no CMS permissions, so without this command "
            "they could not edit the post attributed to them.",
        )

        report = grant_permissions_to_authors()

        self.assertEqual(report.granted_through_new_group, [post])
        self.assertTrue(self._can_edit(author, post))
        group = Group.objects.get(name=build_page_editing_group_name(post))
        self.assertEqual(
            set(group.page_permissions.values_list("page_id", "permission_id")),
            {(post.pk, _get_change_page_permission().pk)},
            "The new group must grant the editing of this one page and nothing more.",
        )
        self.assertEqual(
            list(group.permissions.all()),
            [_get_cms_access_permission()],
            "Without CMS access the author could not reach the editor at all.",
        )

    def test_the_new_group_does_not_reach_the_author_s_other_pages(self) -> None:
        author = self._create_member("ngaio.walker@example.com")
        toll_road_post = self._create_post("Why we oppose the toll road", author)
        bike_lane_post = BlogPost(title="Bike lanes for Sydney Road", slug="bike-lanes")
        self.news.add_child(instance=bike_lane_post)

        grant_permissions_to_authors()

        self.assertTrue(self._can_edit(author, toll_road_post))
        self.assertFalse(
            self._can_edit(author, bike_lane_post),
            "The author was only credited with the toll-road post, so the bike-lane "
            "post, which has no author, must stay out of their reach.",
        )

    def test_running_again_changes_nothing(self) -> None:
        author = self._create_member("ngaio.walker@example.com")
        post = self._create_post("Why we oppose the toll road", author)
        grant_permissions_to_authors()
        groups_after_first_run = set(Group.objects.all())

        second_report = grant_permissions_to_authors()

        self.assertEqual(second_report.already_editable, [post])
        self.assertEqual(set(Group.objects.all()), groups_after_first_run)

    def test_a_new_author_joins_the_page_s_existing_editing_group(self) -> None:
        original_author = self._create_member("ngaio.walker@example.com")
        post = self._create_post("Why we oppose the toll road", original_author)
        grant_permissions_to_authors()
        group = Group.objects.get(name=build_page_editing_group_name(post))

        new_author = self._create_member("tomas.okafor@example.com")
        post.author = new_author
        post.save()
        report = grant_permissions_to_authors()

        self.assertEqual(report.granted_through_existing_group, [post])
        self.assertIn(group, new_author.groups.all())

    def test_an_author_whose_membership_expired_is_left_alone(self) -> None:
        author = self._create_member("ngaio.walker@example.com", expires_on=PAST_EXPIRY)
        post = self._create_post("Why we oppose the toll road", author)

        report = grant_permissions_to_authors()

        self.assertEqual(report.without_active_membership, [post])
        self.assertFalse(self._can_edit(author, post))
        self.assertFalse(Group.objects.filter(name=build_page_editing_group_name(post)).exists())

    def test_an_author_whose_membership_awaits_approval_is_left_alone(self) -> None:
        author = self._create_member("ngaio.walker@example.com", is_approved=False)
        post = self._create_post("Why we oppose the toll road", author)

        report = grant_permissions_to_authors()

        self.assertEqual(
            report.without_active_membership,
            [post],
            "Only an approved membership is active, so an applicant must not yet be "
            "given CMS access.",
        )

    def test_an_author_who_can_already_edit_the_post_gets_no_new_group(self) -> None:
        author = self._create_member("ngaio.walker@example.com")
        news_editors = Group.objects.create(name="News editors")
        news_editors.permissions.add(_get_cms_access_permission())
        GroupPagePermission.objects.create(
            group=news_editors, page=self.news, permission=_get_change_page_permission()
        )
        author.groups.add(news_editors)
        post = self._create_post("Why we oppose the toll road", author)

        report = grant_permissions_to_authors()

        self.assertEqual(
            report.already_editable,
            [post],
            "Wagtail's page permissions cover a page's whole subtree, so editing rights "
            "on the News index already include its posts.",
        )
        self.assertEqual(list(author.groups.all()), [news_editors])

    def test_a_broader_group_is_never_handed_out(self) -> None:
        author = self._create_member("ngaio.walker@example.com")
        post = self._create_post("Why we oppose the toll road", author)
        # The editors of this post may publish it as well, so the group grants more than
        # editing and must not be given to an author merely to let them edit.
        publishers = Group.objects.create(name="Toll-road campaign publishers")
        publishers.permissions.add(_get_cms_access_permission())
        for codename in ("change_page", "publish_page"):
            GroupPagePermission.objects.create(
                group=publishers,
                page=post,
                permission=Permission.objects.get(
                    content_type=get_default_page_content_type(), codename=codename
                ),
            )

        report = grant_permissions_to_authors()

        self.assertEqual(report.granted_through_new_group, [post])
        self.assertNotIn(publishers, author.groups.all())

    def test_a_group_already_holding_the_name_blocks_the_grant(self) -> None:
        author = self._create_member("ngaio.walker@example.com")
        post = self._create_post("Why we oppose the toll road", author)
        # Somebody gave the name to a group with no permissions at all, so it is not a
        # page-editing group that could be reused.
        Group.objects.create(name=build_page_editing_group_name(post))

        report = grant_permissions_to_authors()

        self.assertEqual(report.blocked_by_group_name, [post])
        self.assertFalse(self._can_edit(author, post))

    def test_a_long_title_is_shortened_to_fit_the_group_name(self) -> None:
        max_length = Group._meta.get_field("name").max_length
        author = self._create_member("ngaio.walker@example.com")
        long_title = (
            "A detailed response to the state government's consultation on the proposed "
            "North East Link tollway, its interchanges, and the loss of parkland along "
            "the Yarra River corridor"
        )
        self.assertGreater(len(long_title), max_length, "The title must overflow the name.")
        post = self._create_post(long_title, author)

        report = grant_permissions_to_authors()

        self.assertEqual(report.granted_through_new_group, [post])
        self.assertEqual(len(build_page_editing_group_name(post)), max_length)

    def test_a_dry_run_saves_nothing(self) -> None:
        author = self._create_member("ngaio.walker@example.com")
        post = self._create_post("Why we oppose the toll road", author)
        groups_before = set(Group.objects.all())

        output = io.StringIO()
        call_command(COMMAND_NAME, "--dry-run", stdout=output)

        self.assertEqual(set(Group.objects.all()), groups_before)
        self.assertFalse(self._can_edit(author, post))
        self.assertIn("dry run", output.getvalue())

    def test_the_command_reports_its_grants(self) -> None:
        author = self._create_member("ngaio.walker@example.com")
        post = self._create_post("Why we oppose the toll road", author)

        output = io.StringIO()
        call_command(COMMAND_NAME, "--verbosity", "2", stdout=output)

        self.assertIn(post.title, output.getvalue())
        self.assertTrue(self._can_edit(author, post))
