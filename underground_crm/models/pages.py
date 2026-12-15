import dataclasses
import datetime
import logging
import uuid
import zoneinfo

from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.syndication.views import Feed
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import models
from django.http import (
    HttpRequest,
    HttpResponse,
)
from django.urls import (
    Resolver404,
    resolve,
)
from django.utils import timezone
from django.utils.cache import patch_cache_control
from django.utils.functional import cached_property
from django.utils.html import strip_tags
from django.utils.text import Truncator
from django.utils.translation import gettext_lazy as _
from modelcluster.contrib.taggit import ClusterTaggableManager
from modelcluster.fields import ParentalKey
from taggit.models import TaggedItemBase
from timezone_field import TimeZoneField
from wagtail.admin.forms import WagtailAdminPageForm
from wagtail.admin.panels import (
    FieldPanel,
    InlinePanel,
    MultiFieldPanel,
    ObjectList,
    TabbedInterface,
)
from wagtail.blocks import (
    BlockQuoteBlock,
    CharBlock,
    ChoiceBlock,
    RawHTMLBlock,
    RichTextBlock,
    StreamValue,
    StructBlock,
)
from wagtail.contrib.routable_page.models import (
    RoutablePageMixin,
    route,
)
from wagtail.images.blocks import ImageChooserBlock
from wagtail.models import (
    Page,
    PageViewRestriction,
)
from wagtail.query import PageQuerySet
from wagtail.users.models import UserProfile

from underground_crm.blocks import (
    AddressInputBlock,
    ButtonBlock,
    CheckboxesInputBlock,
    CheckboxInputBlock,
    DateInputBlock,
    DateTimeInputBlock,
    DecimalInputBlock,
    DropdownInputBlock,
    EmailInputBlock,
    FloatInputBlock,
    IntegerInputBlock,
    MultilineTextInputBlock,
    PersonFieldBlock,
    RadioButtonsInputBlock,
    TextInputBlock,
    TimeInputBlock,
    URLInputBlock,
    contains_raw_html,
    default_registration_body,
    registration_person_field_names,
)
from underground_crm.fields import DeclaredBlocksStreamField
from underground_crm.forms.address import (
    StructuredAddressField,
    SubmittedAddress,
)
from underground_crm.image_alignment import (
    DEFAULT_IMAGE_ALIGNMENT,
    ImageAlignment,
)
from underground_crm.panels import ReadOnlyPanel

from .address import Address
from .form_submission import FormSubmission
from .membership import MembershipType
from .person import Tag

logger = logging.getLogger(__name__)

# The choices of the Image block's alignment. The stored values are the
# ImageAlignment enum, shared with underground_crm.legacy_html, which picks one
# when importing legacy pages. Plain ``.value`` strings are used (rather than
# the enum members) so that migrations serialize them as ordinary strings.
IMAGE_ALIGNMENT_LABELS = {
    ImageAlignment.FULL_WIDTH: _("Full width"),
    ImageAlignment.LEFT: _("Left aligned"),
    ImageAlignment.RIGHT: _("Right aligned"),
    ImageAlignment.HALF_WIDTH: _("Half width"),
}
IMAGE_ALIGNMENT_CHOICES = [
    (alignment.value, IMAGE_ALIGNMENT_LABELS[alignment]) for alignment in ImageAlignment
]


class PageWithMetadataForm(WagtailAdminPageForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from django.contrib.auth import get_user_model

        User = get_user_model()
        if "author" in self.fields:
            self.fields["author"].queryset = User.objects.order_by(
                "-is_admin", "-is_staff", "first_name", "last_name"
            )

    def clean(self):
        cleaned_data = super().clean()
        if not getattr(self.for_user, "has_html_permission", False):
            # add_error() removes the field from cleaned_data, so the fields are
            # selected before any error is added.
            fields_with_raw_html = [
                field_name
                for field_name, value in cleaned_data.items()
                if isinstance(value, StreamValue) and contains_raw_html(value.stream_block, value)
            ]
            for field_name in fields_with_raw_html:
                self.add_error(
                    field_name,
                    _(
                        "This field contains Raw HTML blocks. "
                        "You need HTML permission to save it. "
                        "Ask an admin to remove the Raw HTML blocks or grant you permission."
                    ),
                )
        return cleaned_data


class PageWithMetadata(Page):
    """
    Abstract base class for pages that carry Open Graph metadata and
    automatic cache-control headers.

    Provides search_image and og_type fields (with og_image and site_name,
    which fall back to the page's site), a standard set of
    promote_panels covering the OG properties shared by all concrete
    page types that inherit from this class, and cache-time logic that
    suppresses public caching for pages that require a login.
    """

    DEFAULT_CACHE_TTL: int = 3600

    search_image = models.ForeignKey(
        "wagtailimages.Image",
        verbose_name=_("Search image"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    og_type_override = models.CharField(
        max_length=50,
        null=True,
        blank=True,
        verbose_name=_("Open Graph type override"),
        help_text=_(
            "Override the 'og:type' meta value (see https://ogp.me/#types for valid "
            "values). Leave blank to use this page type's default."
        ),
    )

    @property
    def og_type(self) -> str:
        return self.og_type_override or "website"

    @cached_property
    def _site(self):
        """The Site that this page belongs to, kept for the lifetime of this instance, since
        each call of Page.get_site() is a database query."""
        return self.get_site()

    @cached_property
    def og_image(self):
        """The image offered as og:image: this page's search_image, or else that of the
        root page of the site that this page belongs to. None when neither is set."""
        if self.search_image_id is not None:
            return self.search_image
        site = self._site
        if site is None or site.root_page_id == self.pk:
            return None
        return getattr(site.root_page.specific, "search_image", None)

    @cached_property
    def site_name(self) -> str:
        """The name of the site that this page belongs to, as set on its Wagtail Site,
        or else WAGTAIL_SITE_NAME. Offered as og:site_name."""
        site = self._site
        return (site.site_name if site else "") or settings.WAGTAIL_SITE_NAME

    include_in_sitemap = models.BooleanField(
        default=True,
        verbose_name=_("Include in sitemap"),
        help_text=_("Whether this page is listed in the sitemap.xml offered to search engines."),
    )

    def get_sitemap_urls(self, request=None):
        if not self.include_in_sitemap:
            return []
        return super().get_sitemap_urls(request)

    cache_ttl_override = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Cache TTL override (seconds)"),
        help_text=_(
            "Override the automatically calculated cache duration in seconds. "
            "Setting this to 0 will disable caching entirely. "
            "Leave blank to use the calculated value."
        ),
    )

    base_form_class = PageWithMetadataForm

    @property
    def cache_time(self) -> int:
        if self.cache_ttl_override is not None:
            return self.cache_ttl_override
        return self._calculated_cache_time()

    def _calculated_cache_time(self) -> int:
        """Return the number of seconds this page may be cached by a shared cache.

        Resolves the page's own URL path to find the view that serves it, then
        checks whether authentication is required.  Returns 0 if the page must
        not be cached publicly; returns DEFAULT_CACHE_TTL otherwise.

        Subclasses can override this method to apply finer-grained rules.
        """
        url_parts = self.get_url_parts()
        if not url_parts:
            return 0
        _, _, page_path = url_parts  # Omit site ID and root URL

        try:
            match = resolve(page_path)
        except Resolver404:
            return 0

        # Plain Django views can advertise a login requirement via this attribute.
        if getattr(match.func, "login_required", False):
            return 0

        # Wagtail pages all route through wagtail.views.serve, so check the
        # page-level privacy restrictions directly.
        for restriction in self.get_view_restrictions():
            if restriction.restriction_type in (
                PageViewRestriction.LOGIN,
                PageViewRestriction.GROUPS,
            ):
                return 0

        return self.DEFAULT_CACHE_TTL

    def _apply_cache_control(self, response: HttpResponse) -> HttpResponse:
        """Stamp the page's calculated cache policy onto any response derived
        from this page — the page itself, or a sub-route such as a feed."""
        ttl = self.cache_time
        if ttl > 0:
            patch_cache_control(response, max_age=ttl, s_maxage=ttl, public=True)
        else:
            patch_cache_control(response, no_store=True)
        return response

    def serve(self, request, *args, **kwargs):
        return self._apply_cache_control(super().serve(request, *args, **kwargs))

    def save(self, *args, **kwargs):
        if not self.seo_title:
            self.seo_title = self.title
        super().save(*args, **kwargs)

    SUMMARY_WORD_LIMIT: int = 60

    @property
    def summary(self) -> str:
        """A plain-text summary of the page: the meta description if the
        editor wrote one, otherwise the opening words of the body. Used for
        feed item descriptions and index-page listings."""
        if self.search_description:
            return self.search_description
        body = getattr(self, "body", None)
        if body is None:
            return ""
        return Truncator(strip_tags(str(body))).words(self.SUMMARY_WORD_LIMIT)

    promote_panels = [
        FieldPanel("slug"),
        FieldPanel("seo_title", heading="og:title"),
        FieldPanel("search_description", heading="og:description"),
        FieldPanel("search_image", heading="og:image"),
        FieldPanel("og_type_override", heading="og:type"),
    ]

    visibility_panels = [
        FieldPanel("show_in_menus"),
        FieldPanel("include_in_sitemap"),
        FieldPanel("go_live_at", heading=_("Publication time")),
        FieldPanel("expire_at", heading=_("Expiration time")),
        FieldPanel("cache_ttl_override"),
        ReadOnlyPanel("cache_time", heading=_("Calculated cache time (seconds)")),
    ]

    class Meta:
        abstract = True


BASIC_PAGE_BLOCKS = [
    (
        "rich_text",
        RichTextBlock(
            features=[
                "h2",
                "h3",
                "h4",
                "bold",
                "italic",
                "underline",
                "subscript",
                "link",
                "ol",
                "ul",
                "hr",
                "blockquote",
                "image",
            ],
            label=_("Rich Text"),
        ),
    ),
    (
        "html",
        RawHTMLBlock(
            label=_("Raw HTML"),
            help_text=_(
                "Paste raw HTML directly. "
                "Useful for migrating existing content or embedding custom markup."
            ),
        ),
    ),
    (
        "image",
        StructBlock(
            [
                ("image", ImageChooserBlock()),
                ("caption", CharBlock(required=False)),
                (
                    "alignment",
                    ChoiceBlock(
                        choices=IMAGE_ALIGNMENT_CHOICES,
                        default=DEFAULT_IMAGE_ALIGNMENT.value,
                    ),
                ),
            ],
            icon="image",
            label=_("Image"),
            template="underground_crm/blocks/image_block.html",
        ),
    ),
    ("blockquote", BlockQuoteBlock(label=_("Blockquote"))),
    ("button", ButtonBlock()),
]


class BasicPage(PageWithMetadata):
    """
    A general-purpose content page built on StreamField. Supports rich text,
    raw HTML, images, and blockquotes as composable blocks.

    The Raw HTML block makes it straightforward to migrate content from
    other platforms by pasting existing markup directly.

    Marked non-creatable so that theme repos can subclass or replace it
    without editors seeing a duplicate entry in the page chooser.
    """

    is_creatable = False

    legacy_id = models.PositiveIntegerField(blank=True, null=True)
    body = DeclaredBlocksStreamField(
        BASIC_PAGE_BLOCKS,
        use_json_field=True,
        blank=True,
    )
    show_slug_as_breadcrumb = models.BooleanField(
        default=False,
        verbose_name=_("Show slug as breadcrumb"),
        help_text=_(
            "If disabled (the default), the pages beneath this one are "
            "addressed directly beneath this page's own parent, so their "
            "URLs omit this page's slug — the way the legacy CMS lays out "
            "its pages. If enabled, their URLs are nested beneath this "
            "page's own URL as usual."
        ),
    )

    content_panels = Page.content_panels + [
        FieldPanel("body"),
    ]

    visibility_panels = PageWithMetadata.visibility_panels + [
        FieldPanel("show_slug_as_breadcrumb"),
    ]

    edit_handler = TabbedInterface(
        [
            ObjectList(content_panels, heading=_("Content")),
            ObjectList(PageWithMetadata.promote_panels, heading=_("Metadata")),
            ObjectList(visibility_panels, heading=_("Visibility")),
        ]
    )

    class Meta:
        verbose_name = _("Basic Page")

    def save(self, *args, **kwargs):
        if self.is_site_root():
            # A site root's slug is never part of a URL, so there is nothing
            # to hide. Were its children addressed beneath its parent (the
            # tree root), their URLs would fall outside the site altogether.
            self.show_slug_as_breadcrumb = True
        breadcrumb_changed = False
        if self.pk is not None:
            previous = (
                BasicPage.objects.filter(pk=self.pk)
                .values_list("show_slug_as_breadcrumb", flat=True)
                .first()
            )
            breadcrumb_changed = previous is not None and previous != self.show_slug_as_breadcrumb
        super().save(*args, **kwargs)
        if breadcrumb_changed:
            self._realign_child_url_paths()

    def _realign_child_url_paths(self) -> None:
        """
        Recompute url_path for this page's direct children after
        show_slug_as_breadcrumb changes.

        Page.save() only recalculates url_path when a page's own slug or
        position in the tree changes. Toggling this flag changes how a
        *child's* URL is built without touching the child's own slug, so
        that recalculation has to happen here instead. See
        underground_crm.feed_routing for how the URL is built.
        """
        for child in self.get_children().specific():
            old_url_path = child.url_path
            new_url_path = child.set_url_path(self)
            if new_url_path != old_url_path:
                child.save(update_fields=["url_path"], clean=False)
                child._update_descendant_url_paths(old_url_path, new_url_path)


# One entry per kind of visitor input. Most are answered by typing, with the
# validation and widget of a built-in Wagtail FieldBlock (plus this library's
# own AddressBlock, an Addressr-backed autocomplete input), and the rest offer
# choices the editor lists. The remaining FieldBlock variations are
# deliberately absent: RichTextBlock/RawHTMLBlock/BlockQuoteBlock are already
# content blocks in BASIC_PAGE_BLOCKS, and chooser and embed blocks aren't
# form inputs.
FORM_INPUT_BLOCKS = [
    ("checkbox", CheckboxInputBlock(label=_("Checkbox"), icon="tick-inverse")),
    ("checkboxes", CheckboxesInputBlock(label=_("Checkboxes"), icon="tasks")),
    ("radio_buttons", RadioButtonsInputBlock(label=_("Radio buttons"), icon="radio-full")),
    ("dropdown", DropdownInputBlock(label=_("Drop-down list"), icon="list-ul")),
    ("text", TextInputBlock(label=_("Text"), icon="pilcrow")),
    ("multiline_text", MultilineTextInputBlock(label=_("Multi-line text"))),
    ("email", EmailInputBlock(label=_("Email"), icon="mail")),
    ("address", AddressInputBlock(label=_("Address"), icon="site")),
    ("integer", IntegerInputBlock(label=_("Integer"))),
    ("decimal", DecimalInputBlock(label=_("Decimal"))),
    ("float", FloatInputBlock(label=_("Float"))),
    ("url", URLInputBlock(label=_("URL"), icon="link")),
    ("date", DateInputBlock(label=_("Date"), icon="date")),
    ("time", TimeInputBlock(label=_("Time"), icon="time")),
    ("datetime", DateTimeInputBlock(label=_("Date and time"), icon="date")),
]

FORM_INPUT_BLOCK_NAMES = frozenset(name for name, _block in FORM_INPUT_BLOCKS)

FORM_PAGE_BLOCKS = BASIC_PAGE_BLOCKS + FORM_INPUT_BLOCKS


def with_form_field_ids(blocks: list) -> list:
    """
    The given stream children, each guaranteed to carry an id.

    Wagtail assigns a stream child its id when the page holding it is saved, so
    the children of a page that has never been saved — the blocks a
    StreamField's default puts on a freshly created page, and any block the
    editor has just added — have none. The visitor form keys one field per input
    block by that id (see forms.form_submission._field_name), so without one
    every block would key the same field, and a preview of an unsaved page would
    render (at best) a single mangled question.

    The ids handed out here belong to this in-memory page alone: an unsaved page
    is only ever previewed, and when it is saved Wagtail assigns the ids that
    the submissions of the published page are recorded against.
    """
    for block in blocks:
        if not block.id:
            block.id = str(uuid.uuid4())
    return blocks


class FormServingPage(PageWithMetadata):
    """
    Abstract machinery shared by pages that serve a visitor form built from
    input blocks placed in their body (FormPage, RegistrationPage). Concrete
    subclasses each declare their own body StreamField — Django's multi-table
    inheritance doesn't allow a subclass to redeclare an inherited concrete
    field, so the block set has to be fixed per concrete page — plus an
    `inputs` property selecting the body blocks that become form fields, and
    optionally a different form class.
    """

    class Meta:
        abstract = True

    @property
    def inputs(self):
        """The body's input blocks, as bound blocks (each carries the stream
        child's stable .id plus .block_type, .block, and .value). Concrete
        implementations must pass their selection through
        with_form_field_ids()."""
        raise NotImplementedError

    def get_submission_form_class(self):
        """Overridable hook so subclasses (e.g. EventPage, RegistrationPage)
        can swap in a form that processes the submission differently."""
        from underground_crm.forms.form_submission import FormSubmissionForm

        return FormSubmissionForm

    def get_context(self, request, *args, **kwargs):
        form_class = self.get_submission_form_class()

        context = super().get_context(request, *args, **kwargs)
        submitted = False
        if request.method == "POST":
            form = form_class(request.POST, request=request, page=self)
            if form.is_valid():
                form.save()
                submitted = True
                form = form_class(request=request, page=self)
        else:
            form = form_class(request=request, page=self)
        context["form"] = form
        context["submitted"] = submitted
        return context

    def _calculated_cache_time(self) -> int:
        """Never cache by default, because the page differs per visitor. Its
        form carries a CSRF token, which is valid only alongside the cookie of
        the visitor that it was issued to; an anonymous visitor is asked for
        their name and email address, which a logged-in visitor is not; and
        subclasses add more of the visitor's own details (a RegistrationPage
        pre-fills their answers, a SubscriptionPage lists their memberships and
        subscriptions). A cached copy would serve one visitor's page to the
        next. Editors can still set cache_ttl_override."""
        return 0


class FormPage(FormServingPage):
    """
    A page built on StreamField that can host a form. Extends BasicPage's
    block set with one block per built-in Wagtail FieldBlock variation
    (checkbox, text, date, ...), so editors can interleave questions with
    ordinary rich content. Each input block carries the question shown to
    the visitor (its label), optional help text, whether it must be
    answered, and, depending on the kind of input, its choices or an
    example answer shown as placeholder text.

    Not a BasicPage subclass: BasicPage's body field is fixed to
    BASIC_PAGE_BLOCKS (see FormServingPage on why the block set is fixed per
    concrete page), so FormPage mirrors BasicPage's definition instead.

    On a valid submission, a FormSubmission is recorded (see
    underground_crm.forms.form_submission.FormSubmissionForm for the actual
    logic). For authenticated submissions only, tags_to_apply are added to
    the submitting Person — unauthenticated submissions are never allowed to
    modify a Person record, verified or otherwise.
    """

    is_creatable = True

    # Whether a visitor who is not logged in is asked for their email address
    # and name, so that their answers can be filed under a Person (see
    # FormSubmissionForm). A page that identifies its visitors some other way,
    # such as SubscriptionPage, turns this off.
    should_request_signup_fields: bool = True

    body = DeclaredBlocksStreamField(
        FORM_PAGE_BLOCKS,
        use_json_field=True,
        blank=True,
    )
    tags_to_apply = ClusterTaggableManager(
        through="FormPageTag",
        blank=True,
        related_name="form_pages",
        verbose_name=_("Tags to apply on submission"),
        help_text=_("Applied to the submitting Person's record. Authenticated submissions only."),
    )

    content_panels = Page.content_panels + [
        FieldPanel("body"),
        FieldPanel("tags_to_apply"),
    ]

    edit_handler = TabbedInterface(
        [
            ObjectList(content_panels, heading=_("Content")),
            ObjectList(PageWithMetadata.promote_panels, heading=_("Metadata")),
            ObjectList(PageWithMetadata.visibility_panels, heading=_("Visibility")),
        ]
    )

    class Meta:
        verbose_name = _("Form Page")

    @property
    def inputs(self):
        return with_form_field_ids(
            [block for block in self.body if block.block_type in FORM_INPUT_BLOCK_NAMES]
        )


class FormPageTag(TaggedItemBase):
    """Explicit through model for FormPage.tags_to_apply, carrying a UUID PK (rather than an integer) for facilitating
    federation."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    content_object = ParentalKey(FormPage, on_delete=models.CASCADE, related_name="tagged_items")
    tag = models.ForeignKey(Tag, related_name="tagged_form_pages", on_delete=models.CASCADE)

    class Meta:
        unique_together = [("content_object", "tag")]


# RegistrationPage forms are made of Person-field blocks only — the generic
# FORM_INPUT_BLOCKS are absent because their answers would have nowhere to go:
# a registration submission updates the Person record instead of creating a
# FormSubmission, so free-form questions belong on a FormPage.
REGISTRATION_PAGE_BLOCKS = BASIC_PAGE_BLOCKS + [
    ("person_field", PersonFieldBlock()),
]


class RegistrationPage(FormServingPage):
    """
    A page whose form reads and writes the submitting visitor's own Person
    record, instead of recording a FormSubmission. A newly created page starts
    with one Person-field block per whitelisted field (see
    default_registration_body() in blocks.py); editors delete the details they
    do not want to collect, reorder the rest, and interleave them with ordinary
    content. Which Person fields may be exposed at all is governed by the
    whitelist (registration_person_field_names() in blocks.py), applied at
    render time so that removing a field from the whitelist retroactively
    disables it on already-published pages.

    Authenticated visitors see their current values pre-filled and update
    their own record. Anonymous visitors can only register — a new Person is
    created for an unknown email address, while an existing one is rejected
    with a prompt to log in, because an unauthenticated submission is never
    allowed to modify an existing Person record (the same stance as
    FormSubmissionForm, held more strictly here since profile fields are
    written rather than just tags).
    """

    is_creatable = True

    body = DeclaredBlocksStreamField(
        REGISTRATION_PAGE_BLOCKS,
        use_json_field=True,
        blank=True,
        default=default_registration_body,
    )
    tags_to_apply = ClusterTaggableManager(
        through="RegistrationPageTag",
        blank=True,
        related_name="registration_pages",
        verbose_name=_("Tags to apply on registration"),
        help_text=_("Applied to the registering Person's record."),
    )
    membership = models.ForeignKey(
        MembershipType,
        verbose_name=_("Membership"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="registration_pages",
        help_text=_(
            "Granted to the registering Person on submission, unless they "
            "already hold one of this type (active or not)."
        ),
    )

    content_panels = Page.content_panels + [
        FieldPanel("body"),
        FieldPanel("tags_to_apply"),
        FieldPanel("membership"),
    ]

    edit_handler = TabbedInterface(
        [
            ObjectList(content_panels, heading=_("Content")),
            ObjectList(PageWithMetadata.promote_panels, heading=_("Metadata")),
            ObjectList(PageWithMetadata.visibility_panels, heading=_("Visibility")),
        ]
    )

    class Meta:
        verbose_name = _("Registration Page")

    @property
    def inputs(self):
        allowed = set(registration_person_field_names())
        return with_form_field_ids(
            [
                block
                for block in self.body
                if block.block_type == "person_field" and block.value["field"] in allowed
            ]
        )

    def get_submission_form_class(self):
        from underground_crm.forms.registration import RegistrationForm

        return RegistrationForm

    def offers_membership_to(self, person) -> bool:
        """
        Whether this page should offer `person` its membership type with an
        "Add membership" button: it must grant one, and the person must not
        already hold a current membership of that type, whether approved or
        still awaiting approval, because nobody may hold two memberships of
        the same type at once. A person whose membership of the type has
        expired or been cancelled is offered it again, which is the only way
        back in, because submitting the form never grants a type the person
        has held before (see RegistrationForm._grant_membership).
        """
        if self.membership_id is None or not person.is_authenticated:
            return False
        return not person.memberships.current().filter(type_id=self.membership_id).exists()

    def get_context(self, request, *args, **kwargs) -> dict:
        context = super().get_context(request, *args, **kwargs)
        context["offers_membership"] = self.offers_membership_to(request.user)
        return context


class RegistrationPageTag(TaggedItemBase):
    """Explicit through model for RegistrationPage.tags_to_apply, carrying a UUID PK for federation support."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    content_object = ParentalKey(
        RegistrationPage, on_delete=models.CASCADE, related_name="tagged_items"
    )
    tag = models.ForeignKey(Tag, related_name="tagged_registration_pages", on_delete=models.CASCADE)

    class Meta:
        unique_together = [("content_object", "tag")]


class UndergroundBasicPage(BasicPage):
    """
    Extends BasicPage with a table-of-contents control.
    """

    show_toc = models.BooleanField(
        default=False,
        help_text=_("Show the table-of-contents sidebar for this page."),
        verbose_name=_("Show table of contents"),
    )
    default = True

    content_panels = BasicPage.content_panels + [
        FieldPanel("show_toc"),
    ]

    edit_handler = TabbedInterface(
        [
            ObjectList(content_panels, heading=_("Content")),
            ObjectList(PageWithMetadata.promote_panels, heading=_("Metadata")),
            ObjectList(BasicPage.visibility_panels, heading=_("Visibility")),
        ]
    )

    class Meta:
        verbose_name = _("Basic Page")


class FeedRoutedIndexMixin(RoutablePageMixin):
    """
    Adds `rss/` and `atom/` sub-routes to an index page, serving syndication
    feeds of the page's children. Concrete pages provide their feed classes
    via get_rss_feed_class() / get_atom_feed_class(), importing them lazily
    because underground_crm.feeds imports the page models from this module.
    """

    def get_rss_feed_class(self) -> type[Feed]:
        raise NotImplementedError

    def get_atom_feed_class(self) -> type[Feed]:
        raise NotImplementedError

    @route(r"^$")
    def index_route(self, request: HttpRequest) -> HttpResponse:
        """Serve the page itself through the ordinary Page.serve() path.

        RoutablePageMixin's default index route renders the template directly,
        which would bypass PageWithMetadata.serve() and lose the cache-control
        headers it applies.
        """
        return self.serve(request)

    @route(r"^rss/$", name="rss_feed")
    def rss_feed_route(self, request: HttpRequest) -> HttpResponse:
        return self._serve_feed(request, self.get_rss_feed_class())

    @route(r"^atom/$", name="atom_feed")
    def atom_feed_route(self, request: HttpRequest) -> HttpResponse:
        return self._serve_feed(request, self.get_atom_feed_class())

    def _serve_feed(self, request: HttpRequest, feed_class: type[Feed]) -> HttpResponse:
        """Feed instances are Django views; calling one renders the feed.
        A fresh instance is created per request, so the Feed machinery never
        shares per-request state between visitors."""
        return self._apply_cache_control(feed_class()(request, index_page=self))


_UTC = datetime.timezone.utc
_DISTANT_PAST = datetime.datetime.min.replace(tzinfo=_UTC)
_DISTANT_FUTURE = datetime.datetime.max.replace(tzinfo=_UTC)


def feed_item_date(page: Page) -> datetime.datetime | None:
    """The date a feed presents for a page: an event's start time, any other
    page's first publication time."""
    if isinstance(page, EventPage):
        return page.start_time
    return page.first_published_at


@dataclasses.dataclass(frozen=True)
class FeedItem:
    """
    One entry in a FeedPage listing — either a local page or an item fetched
    from an external feed subscription (`page` is None for the latter).
    """

    title: str
    url: str
    date: datetime.datetime | None
    summary: str
    # The subscribed organization's name; empty for local items.
    source_title: str
    page: Page | None = None

    @property
    def is_external(self) -> bool:
        return self.page is None

    @classmethod
    def from_page(cls, page: PageWithMetadata) -> "FeedItem":
        return cls(
            title=page.title,
            url=page.url,
            date=feed_item_date(page),
            summary=page.summary,
            source_title="",
            page=page,
        )


DEFAULT_PAGE_SIZE = 10


class FeedPage(FeedRoutedIndexMixin, BasicPage):
    """
    A paginated index page listing dated items: its own live descendants
    (blog posts and events), optionally merged with items fetched on demand
    from external feed subscriptions — another organization's blog or event
    calendar shown alongside our own. Serves RSS and Atom feeds of its
    local items at `rss/` and `atom/` beneath its own URL; external items
    stay out of that syndicated output (see underground_crm.feeds).

    The legacy importer maps both the "Blog" and "Calendar" legacy page
    types to this model; the two differ only in `ordering`.
    """

    is_creatable = True

    class Ordering(models.TextChoices):
        NEWEST_FIRST = "newest_first", _("Newest first (blog)")
        SOONEST_FIRST = "soonest_first", _("Soonest first, upcoming only (events)")

    SOURCE_QUERY_PARAM = "source"
    SOURCE_LOCAL = "local"

    page_size = models.PositiveIntegerField(
        default=DEFAULT_PAGE_SIZE,
        help_text=_("Number of items to display per page."),
    )
    ordering = models.CharField(
        max_length=20,
        choices=Ordering.choices,
        default=Ordering.NEWEST_FIRST,
        help_text=_(
            "Newest first lists items by publication date, like a blog. "
            "Soonest first lists only items dated in the future, like an "
            "events calendar."
        ),
    )
    fallback_section = DeclaredBlocksStreamField(
        BASIC_PAGE_BLOCKS,
        use_json_field=True,
        blank=True,
        verbose_name=_("Fallback section"),
        help_text=_(
            "Shown beneath the listing when its first page is not full, such as "
            "a section about previous events."
        ),
    )
    content_panels = BasicPage.content_panels + [
        FieldPanel("page_size"),
        FieldPanel("ordering"),
        FieldPanel("fallback_section"),
        InlinePanel(
            "subscriptions",
            heading=_("External feed subscriptions"),
            label=_("Subscription"),
        ),
    ]

    edit_handler = TabbedInterface(
        [
            ObjectList(content_panels, heading=_("Content")),
            ObjectList(PageWithMetadata.promote_panels, heading=_("Metadata")),
            ObjectList(BasicPage.visibility_panels, heading=_("Visibility")),
        ]
    )

    class Meta:
        verbose_name = _("Feed Page")

    def local_item_pages(self, *, at: datetime.datetime | None = None) -> list[Page]:
        """The live, public descendant pages this feed lists, in the page's
        ordering. A soonest-first feed shows upcoming events only (posts are
        never dated in the future); a newest-first feed shows posts and any
        events together, most recent date first. `at` overrides the
        reference time for the upcoming-events cutoff."""
        if self.ordering == self.Ordering.SOONEST_FIRST:
            return list(EventPage.upcoming(within=self, at=at))
        posts = list(BlogPost.published(within=self))
        events = list(EventPage.objects.live().public().descendant_of(self))
        return sorted(
            posts + events,
            key=lambda page: feed_item_date(page) or _DISTANT_PAST,
            reverse=True,
        )

    def feed_items(
        self,
        *,
        include_external: bool = True,
        at: datetime.datetime | None = None,
    ) -> list[FeedItem]:
        """The listing's entries: local pages, merged (unless filtered out
        by the visitor) with items from this page's external feed
        subscriptions, fetched on demand through a TTL cache (see
        underground_crm.external_feeds). External items appear only in this
        HTML-facing listing, never in the syndicated RSS/Atom output."""
        from underground_crm.external_feeds import get_external_feed

        reference_time = at if at is not None else timezone.now()
        items = [FeedItem.from_page(page) for page in self.local_item_pages(at=at)]
        if include_external:
            for subscription in self.subscriptions.all():
                for entry in get_external_feed(subscription.url):
                    if self.ordering == self.Ordering.SOONEST_FIRST and (
                        entry.published_at is None or entry.published_at < reference_time
                    ):
                        continue
                    items.append(entry.as_feed_item(source_title=subscription.title))
        if self.ordering == self.Ordering.SOONEST_FIRST:
            items.sort(key=lambda item: item.date or _DISTANT_FUTURE)
        else:
            items.sort(key=lambda item: item.date or _DISTANT_PAST, reverse=True)
        return items

    def should_display_fallback(self, item_count: int) -> bool:
        """Whether the listing displays its fallback section: only when the
        section has content and the listing's first page is not full. A
        listing that fits on its first page has no other page, so the
        section is never displayed beside a pagination link."""
        return bool(self.fallback_section) and item_count < self.page_size

    def get_context(self, request, *args, **kwargs) -> dict:
        context = super().get_context(request, *args, **kwargs)
        source = request.GET.get(self.SOURCE_QUERY_PARAM, "")
        items = self.feed_items(include_external=source != self.SOURCE_LOCAL)
        context["feed_items"] = Paginator(items, self.page_size).get_page(request.GET.get("page"))
        context["should_display_fallback"] = self.should_display_fallback(len(items))
        context["source"] = source
        context["has_subscriptions"] = self.subscriptions.exists()
        context["site_name"] = self.site_name
        return context

    def get_rss_feed_class(self) -> type[Feed]:
        from underground_crm.feeds import IndexPageFeed

        return IndexPageFeed

    def get_atom_feed_class(self) -> type[Feed]:
        from underground_crm.feeds import IndexPageAtomFeed

        return IndexPageAtomFeed


class FeedChildPageMixin(models.Model):
    """
    Shared by page types that live directly beneath a FeedPage (BlogPost,
    EventPage). Whether the feed's slug appears in their URL is decided by
    the feed's show_slug_as_breadcrumb flag, like any other BasicPage's.

    Carries an intro StreamField, rendered ahead of the page's body by
    basic_page.html's intro_content block — a short lede distinct from the
    body content, e.g. a standfirst above a blog post or a summary above an
    event's details.
    """

    intro = DeclaredBlocksStreamField(
        BASIC_PAGE_BLOCKS,
        use_json_field=True,
        blank=True,
    )

    class Meta:
        abstract = True


class BlogPost(FeedChildPageMixin, UndergroundBasicPage):
    """
    A dated article belonging within a FeedPage index. Themes that subclass
    FeedPage should extend parent_page_types accordingly — Wagtail matches
    the listed classes exactly, not their subclasses.
    """

    parent_page_types = ["underground_crm.FeedPage"]

    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("Author"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    content_panels = Page.content_panels + [
        FieldPanel("intro"),
        FieldPanel("body"),
        FieldPanel("show_toc"),
        FieldPanel("author", heading=_("Author")),
    ]

    edit_handler = TabbedInterface(
        [
            ObjectList(content_panels, heading=_("Content")),
            ObjectList(PageWithMetadata.promote_panels, heading=_("Metadata")),
            ObjectList(PageWithMetadata.visibility_panels, heading=_("Visibility")),
        ]
    )

    @classmethod
    def published(cls, *, within: Page | None = None) -> PageQuerySet:
        """Live, publicly visible posts, newest first — the selection shared
        by the FeedPage HTML listing and its feeds. `within` narrows the
        result to descendants of one index page."""
        posts = cls.objects.live().public().order_by("-first_published_at")
        if within is not None:
            posts = posts.descendant_of(within)
        return posts


def get_site_time_zone() -> str:
    """The time zone of an event that was made without the admin form, such as an imported
    one. The form offers the editor's own time zone instead (see EventPageForm)."""
    return settings.TIME_ZONE


def get_editors_time_zone(editor: AbstractBaseUser | None) -> str:
    """The time zone in the editor's Wagtail account settings, or TIME_ZONE when they have not
    chosen one."""
    if editor is None:
        return settings.TIME_ZONE
    return UserProfile.get_for_user(editor).get_current_time_zone()


class EventPageForm(PageWithMetadataForm):
    """
    Collects an EventPage's venue as a structured address, with the Addressr
    autocomplete, rather than as a choice among every Address record ✅, most
    of which belong to people. Saving the form links the page to its current
    venue when the address is unchanged, and otherwise to a newly saved
    Address, so editing a venue never alters a record that something else
    links to ✅.
    """

    venue_address = StructuredAddressField(label=_("Venue"))

    EVENT_TIME_FIELDS = ("start_time", "end_time")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial.setdefault("venue_address", self.instance.venue)
        if self.instance._state.adding:
            # A new event is offered the editor's own time zone, which they can change,
            # rather than the site's TIME_ZONE ✅.
            self.initial["time_zone"] = get_editors_time_zone(self.for_user)
        # The start and end times are shown as the clocks at the venue show them, in the
        # event's own time zone rather than the editor's ✅. A DateTimeField would show a
        # stored time in the current time zone, which is the editor's when Wagtail renders the
        # form, so the times are given to the form already without a time zone.
        for name in self.EVENT_TIME_FIELDS:
            moment = getattr(self.instance, name)
            if moment is not None:
                self.initial[name] = timezone.make_naive(moment, self.instance.time_zone)

    def full_clean(self):
        """
        Reads the start and end times that were typed in the event's own time zone rather
        than the editor's ✅. A DateTimeField reads a typed time in the current time zone,
        which the Wagtail admin makes the editor's, so the event's time zone is the current
        one while the form is cleaned.
        """
        # An unknown time zone fails its own field, which says so. UTC then stands in for it,
        # because no time is skipped or shown twice in UTC, so the start and end times can't
        # raise errors of their own that would only be about the stand-in ✅.
        with timezone.override(self._get_submitted_time_zone() or datetime.UTC):
            super().full_clean()

    def _get_submitted_time_zone(self) -> zoneinfo.ZoneInfo | None:
        try:
            return self.fields["time_zone"].clean(self["time_zone"].data)
        except ValidationError:
            return None

    def save(self, commit=True):
        self.instance.venue = self._resolve_venue(self.cleaned_data.get("venue_address"))
        return super().save(commit=commit)

    def _resolve_venue(self, submitted: SubmittedAddress | None) -> Address | None:
        if submitted is None:
            return None
        candidate = Address.from_components(
            line1=submitted.line1,
            line2=submitted.line2,
            line3=submitted.line3,
            city=submitted.city,
            state=submitted.state,
            postcode=submitted.postcode,
            gnaf_id=submitted.gnaf_id or None,
        )
        existing = self.instance.venue
        if existing is not None and existing.is_equivalent(candidate):
            return existing
        candidate.save()
        return candidate


class EventPage(FeedChildPageMixin, FormPage):
    """
    An event page. Extends FormPage (rather than BasicPage) so staff can add
    arbitrary extra "input" blocks to its body via the CMS, same as any
    FormPage. RSVPs are recorded as EventGuest rows (see EventGuest below) —
    a baseline "how many guests are you bringing" question is always present
    on the rendered form, on top of whatever admin-added inputs exist.

    Events are created beneath a FeedPage index (the same restriction and
    subclassing caveat as BlogPost.parent_page_types).
    """

    is_creatable = True

    parent_page_types = ["underground_crm.FeedPage"]

    host = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    start_time = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Start time"),
        help_text=_(
            "The date and time, as it would be displayed in the local time zone where the event is held."
        ),
    )
    end_time = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("End time"),
    )
    time_zone = TimeZoneField(
        default=get_site_time_zone,
        verbose_name=_("Time zone"),
        help_text=_("The time zone used for defining and displaying the time of the event."),
    )
    venue = models.ForeignKey(Address, null=True, blank=True, on_delete=models.SET_NULL)
    # todo: keep this in sync
    population = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text=_(
            "This is updated automatically. It is only defined as a field so we can migrate legacy events seamlessly."
        ),
    )
    capacity = models.PositiveIntegerField(null=True, blank=True)

    base_form_class = EventPageForm

    content_panels = Page.content_panels + [
        MultiFieldPanel(
            [
                FieldPanel("start_time"),
                FieldPanel("end_time"),
                FieldPanel("time_zone"),
                FieldPanel("venue_address"),
            ],
            heading=_("Time and venue"),
        ),
        FieldPanel("intro"),
        FieldPanel("body"),
        FieldPanel("tags_to_apply"),
    ]

    edit_handler = TabbedInterface(
        [
            ObjectList(content_panels, heading=_("Content")),
            ObjectList(PageWithMetadata.promote_panels, heading=_("Metadata")),
            ObjectList(PageWithMetadata.visibility_panels, heading=_("Visibility")),
        ]
    )

    @property
    def local_start_time(self) -> datetime.datetime | None:
        """The start time as the clocks at the venue would display it."""
        if self.start_time is None:
            return None
        return timezone.localtime(self.start_time, self.time_zone)

    @property
    def local_end_time(self) -> datetime.datetime | None:
        """The end time as the clocks at the venue would display it."""
        if self.end_time is None:
            return None
        return timezone.localtime(self.end_time, self.time_zone)

    @property
    def is_multi_day(self):
        if self.start_time and self.end_time:
            return self.local_start_time.date() != self.local_end_time.date()
        return False

    @property
    def has_started(self) -> bool | None:
        if not self.start_time:
            return None
        return self.start_time <= timezone.now()

    def __str__(self):
        return self.slug or self.title

    def get_submission_form_class(self):
        from underground_crm.forms.event_guest import EventGuestForm

        return EventGuestForm

    @classmethod
    def upcoming(
        cls,
        *,
        within: Page | None = None,
        at: datetime.datetime | None = None,
    ) -> PageQuerySet:
        """Live, publicly visible events that have not yet started, soonest
        first — the selection shared by the FeedPage HTML listing and its
        feeds. Events without a start time are excluded, as they cannot
        be placed in a schedule. `within` narrows the result to descendants
        of one index page; `at` overrides the reference time so callers
        (particularly tests) can pin it instead of using the current time.
        """
        reference_time = at if at is not None else timezone.now()
        events = (
            cls.objects.live()
            .public()
            .filter(start_time__gte=reference_time)
            .order_by("start_time")
        )
        if within is not None:
            events = events.descendant_of(within)
        return events


class EventGuest(FormSubmission):
    """
    An RSVP to an EventPage. Extends FormSubmission (rather than adding a
    generic SubmittedField for guest count) so that, for a bare
    event page with no admin-added extra questions, this row alone fully
    describes the RSVP: is_authenticated/person/email_address (inherited)
    identify who's coming, and extra_guests says how many people they're
    bringing. Any admin-added extra questions on the page still produce
    ordinary SubmittedField rows against this same submission.
    """

    extra_guests = models.PositiveIntegerField(
        default=0,
        verbose_name=_("Extra guests"),
        help_text=_("How many guests will be accompanying you?"),
    )
