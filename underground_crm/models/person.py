import uuid
from datetime import date

from django.conf import settings
from django.contrib.auth.models import (
    AbstractBaseUser,
    BaseUserManager,
    PermissionsMixin,
)
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from djmoney.models.fields import MoneyField
from phonenumber_field.modelfields import PhoneNumberField
from taggit.managers import TaggableManager
from taggit.models import (
    TagBase,
    TaggedItemBase,
)

from ..contactability import (
    validate_domain_name,
    validate_person_email,
)
from ..history import TrackedChangeHistoricalRecords
from ..person_titles import clean_name_prefix
from .address import Address


class Tag(TagBase):
    """A free-form label that can be applied to any person."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    is_protected = models.BooleanField(
        default=False,
        verbose_name=_("Is protected"),
        help_text=_("Ensures the tag can only be deleted by an admin through the console."),
    )

    class Meta:
        ordering = ["name"]


class PersonManager(BaseUserManager):
    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("Email address is required")
        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_admin", True)
        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")
        return self.create_user(email, password, **extra_fields)


PARTIAL_EMAIL_ADDRESS_LENGTH = 5
# How much of a local part is still shown when the whole of it would fit within
# PARTIAL_EMAIL_ADDRESS_LENGTH. Showing it in full would give the address away, so
# only its first character remains visible ✅.
SHORT_LOCAL_PART_VISIBLE_LENGTH = 1
NAME_FIELD_LENGTH = 100


# The history keeps neither the password hash nor the time of the last login, so that changing
# a password or logging in writes no version of the person ✅. Old password hashes are then not
# kept either.
PERSON_FIELDS_LEFT_OUT_OF_HISTORY = ("password", "last_login")


class Person(AbstractBaseUser, PermissionsMixin):
    """
    Central person/contact record. Serves as both the auth user model and the
    CRM contact. Email is the login credential; username is not used. Note that the verbose names
    and help text will be visible to end users.
    """

    TYPE_PERSON = 0
    TYPE_ORGANISATION = 1
    ENTITY_TYPES = [
        (TYPE_PERSON, _("Person")),
        (TYPE_ORGANISATION, _("Organisation")),
    ]

    SUPPORT_LEVEL_CHOICES = [(i, str(i)) for i in range(1, 6)]
    PRIORITY_LEVEL_CHOICES = [(i, str(i)) for i in range(0, 6)]

    # --- Identity ---
    id = models.UUIDField(
        primary_key=True, default=uuid.uuid4, verbose_name=_("id"), editable=False
    )
    email = models.EmailField(
        unique=True,
        verbose_name=_("Email address"),
        validators=[validate_person_email],
    )
    email_is_bad = models.BooleanField(
        null=True,
        blank=True,
        verbose_name=_("Email address is bad"),
        help_text=_("Can this address actually receive emails?"),
    )
    legacy_id = models.PositiveIntegerField(
        null=True,
        blank=True,
        unique=True,
        db_index=True,
        verbose_name=_("Legacy ID"),
        help_text=_("Person ID from the previous CRM, used for data migration."),
    )
    prefix = models.CharField(max_length=25, null=True, blank=True, verbose_name=_("Name prefix"))
    first_name = models.CharField(
        max_length=NAME_FIELD_LENGTH,
        null=True,
        blank=True,
        help_text=_("As per the electoral roll"),
    )
    middle_name = models.CharField(
        max_length=NAME_FIELD_LENGTH, null=True, blank=True, verbose_name=_("Middle name")
    )
    last_name = models.CharField(
        max_length=NAME_FIELD_LENGTH,
        null=True,
        blank=True,
        verbose_name=_("Last name"),
        help_text=_("Family name"),
    )
    suffix = models.CharField(max_length=20, null=True, blank=True, verbose_name=_("Name suffix"))
    legal_name = models.CharField(
        max_length=200, null=True, blank=True, verbose_name=_("Legal name")
    )  # The AEC separates the family name from other names, so this concatenated "legal_name" is merely a legacy field
    preferred_name = models.CharField(
        max_length=NAME_FIELD_LENGTH,
        null=True,
        blank=True,
        verbose_name=_("Preferred name"),
        help_text=_("First name / nickname"),
    )
    record_type = models.SmallIntegerField(
        choices=ENTITY_TYPES,
        default=TYPE_PERSON,
        verbose_name=_("Entity type"),
        help_text=_("Whether this record represents an individual or an organisation."),
    )

    # --- Contact --- todo: enforce uniqueness during signup
    phone_number = PhoneNumberField(
        null=True,
        blank=True,
        region=settings.PHONE_REGION,
        db_index=True,
        verbose_name=_("Phone number"),
        help_text=_("This should be used for landline phones"),
        # This should only be used if the phone number is not a mobile phone
    )
    mobile_number = PhoneNumberField(
        null=True,
        blank=True,
        region=settings.PHONE_REGION,
        db_index=True,
        verbose_name=_("Mobile number"),
        help_text=_("This field should be used where possible."),
    )
    mobile_opt_in = models.BooleanField(
        default=False,
        verbose_name=_("Mobile opt-in"),
        help_text=_("Opt into occasional SMS updates"),
    )
    is_mobile_bad = models.BooleanField(
        default=False,
        verbose_name=_("Mobile number is bad"),
        help_text=_("Mobile number is known to be invalid or unreachable."),
    )
    # Work number is only here because it was in legacy systems
    work_phone_number = PhoneNumberField(
        null=True,
        blank=True,
        region=settings.PHONE_REGION,
        db_index=True,
        verbose_name=_("Work phone number"),
    )
    twitter_login = models.CharField(
        max_length=100, blank=True, null=True, verbose_name=_("Twitter login")
    )
    facebook_username = models.CharField(
        max_length=100, null=True, blank=True, verbose_name=_("Facebook username")
    )
    # Identity providers might use expiring URLs when users log in, so we need to access the
    # image while we can, and copy it into our own media storage. We name the field `_file`
    # so we can use a custom `profile_picture` for the ModelAdmin.
    profile_picture_file = models.ImageField(
        upload_to="profiles/",
        max_length=255,
        null=True,
        blank=True,
        verbose_name=_("Profile picture"),
        help_text=_("A profile picture imported into our own system."),
    )

    # --- Addresses ---
    submitted_address = models.TextField(
        null=True,
        blank=True,
        verbose_name=_("Submitted address"),
        help_text=_("Raw address string as submitted by the person, before geocoding."),
    )
    home_address = models.OneToOneField(
        Address,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="home_for",
        verbose_name=_("Home address"),
        help_text=_("This shall be used for knowing when to invite them to events nearby."),
    )
    mailing_address = models.OneToOneField(
        Address,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="mailing_for",
        verbose_name=_("Mailing address"),
        help_text=_("Literally just where to send things. No relation to where they live."),
    )
    registered_address = models.OneToOneField(
        Address,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="registered_for",
        verbose_name=_("Registered address"),
        help_text=_("Address as recorded on the electoral roll."),
    )
    billing_address = models.OneToOneField(
        Address,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="billing_for",
        verbose_name=_("Billing address"),
    )
    # --- Professional ---
    website = models.URLField(
        null=True,
        blank=True,
        verbose_name=_("Website"),
        validators=[validate_domain_name],
    )
    bio = models.TextField(
        null=True,
        blank=True,
        verbose_name=_("Biography"),
        help_text=_("Tell us a bit about yourself and your inspirations"),
    )
    description = models.TextField(
        null=True,
        blank=True,
        verbose_name=_("Description"),
        help_text=_("Internal description of the member"),
    )

    # --- Biographical ---
    date_of_birth = models.DateField(
        null=True,
        blank=True,
        verbose_name=_("Date of birth"),
        help_text=_("This is needed for verifying your enrollment details during an audit"),
    )
    gender = models.CharField(
        max_length=50,
        null=True,
        blank=True,
        verbose_name=_("Gender"),
        help_text=_(
            "This is needed for addressing people in gendered languages such as French and Spanish."
        ),
    )
    language_preferences = models.CharField(
        max_length=128,
        null=True,
        blank=True,
        verbose_name=_("Language preferences"),
        help_text=_(
            "The languages property from a user's web browser: https://developer.mozilla.org/en-US/docs/Web/API/Navigator/languages"
        ),
    )

    # --- Tags ---
    tags = TaggableManager(through="PersonTag", blank=True, related_name="people")

    # --- Auth M2M (explicit through models so the PK is UUID, not bigint) ---
    groups = models.ManyToManyField(
        "auth.Group",
        through="PersonGroup",
        verbose_name=_("groups"),
        blank=True,
        help_text=_(
            "The groups this user belongs to. A user will get all permissions "
            "granted to each of their groups."
        ),
        related_name="user_set",
        related_query_name="user",
    )
    user_permissions = models.ManyToManyField(
        "auth.Permission",
        through="PersonPermission",
        verbose_name=_("user permissions"),
        blank=True,
        help_text=_("Specific permissions for this user."),
        related_name="user_set",
        related_query_name="user",
    )

    # --- Engagement & consent ---
    email_opt_in = models.BooleanField(
        default=False,
        verbose_name=_("Email opt-in"),
        help_text=_("Opt into receiving occasional email updates."),
    )
    unsubscribed_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Unsubscribed at"),
        help_text=_("When the person unsubscribed from all emails."),
    )
    is_supporter = models.BooleanField(
        default=True,
        verbose_name=_("Is a supporter"),
        help_text=_(
            "Supporters are not necessarily members, but they are interested observers of "
            "our movement"
        ),
    )
    support_level = models.SmallIntegerField(
        null=True,
        blank=True,
        choices=SUPPORT_LEVEL_CHOICES,
        verbose_name=_("Support level"),
        help_text=_("Manually assigned support rating from 1 (weak) to 5 (strong)."),
    )
    inferred_support_level = models.SmallIntegerField(
        null=True,
        blank=True,
        choices=SUPPORT_LEVEL_CHOICES,
        verbose_name=_("Inferred support level"),
        help_text=_("Support level derived algorithmically."),
    )
    priority_level = models.SmallIntegerField(
        null=True,
        blank=True,
        choices=PRIORITY_LEVEL_CHOICES,
        verbose_name=_("Priority level"),
        help_text=_("Outreach priority from 0 (lowest) to 5 (highest)."),
    )
    is_prospect = models.BooleanField(
        default=False,
        verbose_name=_("Is a prospect"),
        help_text=_("Being cultivated as a potential supporter but not yet confirmed."),
    )
    is_deceased = models.BooleanField(default=False, verbose_name=_("Is deceased"))

    # --- Donation summary (aggregate; individual records are in the Donation model) ---
    is_donor = models.BooleanField(default=False, verbose_name=_("Is a donor"))
    is_fundraiser = models.BooleanField(default=False, verbose_name=_("Is a fundraiser"))
    donations_count = models.PositiveIntegerField(default=0, verbose_name=_("Donations count"))
    donations_amount = MoneyField(
        max_digits=14,
        decimal_places=2,
        default_currency="AUD",
        default=0,
        verbose_name=_("Donations amount"),
        help_text=_("Total amount donated across all time."),
    )
    first_donated_at = models.DateTimeField(null=True, blank=True, verbose_name=_("First donation"))
    last_donated_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Last donated at"))

    # --- Contact preferences ---
    do_not_call = models.BooleanField(default=False, verbose_name=_("Do not call"))
    do_not_contact = models.BooleanField(default=False, verbose_name=_("Do not contact"))

    # --- Profile visibility ---
    is_profile_published = models.BooleanField(
        default=True,
        verbose_name=_("Profile is published"),
        help_text=_("Whether this person's public profile is visible on the site."),
    )
    activity_is_private = models.BooleanField(
        default=False,
        verbose_name=_("Activity is private"),
        help_text=_("Whether this person's activity is hidden from public streams."),
    )

    # --- Relationships ---
    recruiter = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="recruits",
        verbose_name=_("Recruiter"),
        help_text=_("The person who recruited this person to join."),
    )
    point_person = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assigned_contacts",
        verbose_name=_("Point person"),
        help_text=_("Staff member or senior contact responsible for this person."),
    )

    # --- Electoral districts (Australian federal system) ---
    federal_district = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        verbose_name=_("Federal district"),
        help_text="https://electorate.aec.gov.au/",
    )
    state_upper_district = models.CharField(
        max_length=100, null=True, blank=True, verbose_name=_("State upper district")
    )
    state_lower_district = models.CharField(
        max_length=100, null=True, blank=True, verbose_name=_("State lower district")
    )
    council_district = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        verbose_name=_("Council district"),
        help_text=_("Local government area (e.g. City of Moreland)."),
    )
    ward = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        verbose_name=_("Ward"),
        help_text=_("Ward or suburb-level electoral division within the council area."),
    )

    # --- Imported data ---
    membership_number = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        verbose_name=_("Membership number"),
        help_text=_("Membership number from a previous membership system."),
    )

    # --- Django auth fields ---
    is_staff = models.BooleanField(
        default=False,
        verbose_name=_("Is staff"),
        help_text=_("Grants access to the Django admin interface."),
    )
    # These scoped permissions are implemented using ADMINISTRATOR_PERMISSIONS ✅
    is_admin = models.BooleanField(
        default=False,
        verbose_name=_("Is admin"),
        help_text=_(
            "Grants elevated permissions within the CRM, allowing minimal reading of all users, plus the ability to record notes and interactions."
        ),
    )
    is_active = models.BooleanField(
        default=True,
        verbose_name=_("Is active"),
        help_text=_("Inactive users are treated as tombstones."),
    )
    has_html_permission = models.BooleanField(
        default=False,
        verbose_name=_("Has HTML permission"),
        help_text=_("Does this user have permission to create raw HTML for web pages?"),
    )

    # --- Timestamps ---
    # Not auto_now_add: that unconditionally overwrites whatever is assigned before
    # save() on every INSERT, which import_people_csv relies on setting explicitly
    # to the legacy CRM's own join date. A plain default only fills the field in
    # when nothing else was assigned, so an ordinary signup still gets "now" while
    # an explicit value survives a single save() like any other field. Both the
    # Django admin and the API serializers already mark this field read-only in
    # their own layer, so dropping auto_now_add opens no new way to spoof it.
    created_at = models.DateTimeField(
        default=timezone.now, editable=False, verbose_name=_("Created at")
    )
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_("Updated at"))

    objects = PersonManager()
    history = TrackedChangeHistoricalRecords(
        inherit=True, excluded_fields=list(PERSON_FIELDS_LEFT_OUT_OF_HISTORY)
    )

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        verbose_name = _("person")
        verbose_name_plural = _("people")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["last_name", "first_name"]),
            models.Index(fields=["email_opt_in"]),
            models.Index(fields=["is_supporter"]),
            models.Index(fields=["is_donor"]),
        ]

    def __str__(self):
        # This shows only part of the email address ✅, because the admin prints it in many places,
        # such as page titles and the rows about a person, to staff who might not have permission
        # to read the full email address.
        name = self.full_name
        if name:
            return f"{name} ({self.partial_email_address})"
        return self.partial_email_address

    def clean(self):
        super().clean()
        if self.is_admin and not self.is_staff:
            raise ValidationError(
                f"Admins should always be staff members. This is not the case for {self}"
            )

    def save(self, *args, **kwargs):
        # Normalise / validate the name title on every write path — admin,
        # shell, API, import. clean_name_prefix raises InvalidNamePrefixError
        # (a ValueError) for a non-empty value that is not one or more
        # recognised titles, or one that will not fit this field. Callers that
        # must tolerate messy legacy data (the CSV importer) clean the value
        # themselves first and downgrade the error to a warning; here it is
        # deliberately left to propagate. See underground_crm.person_titles.
        self.prefix = clean_name_prefix(
            self.prefix, max_length=self._meta.get_field("prefix").max_length
        )
        super().save(*args, **kwargs)

    @property
    def full_name(self):
        return f"{self.first_name or ''} {self.last_name or ''}".strip()

    @property
    def name_or_email(self):
        return self.full_name or self.email

    @property
    def partial_email_address(self) -> str:
        """Replace a chunk of the email address with an ellipsis, in case an
        unauthorized person happens to be able to see the screen. This sort of
        thing allows Underground CRM to be used in demonstrations.

        A local part no longer than PARTIAL_EMAIL_ADDRESS_LENGTH would otherwise be
        shown in full, so only its first character is kept visible instead."""
        local_part, separator, domain = self.email.partition("@")
        if len(local_part) <= PARTIAL_EMAIL_ADDRESS_LENGTH:
            visible_length = SHORT_LOCAL_PART_VISIBLE_LENGTH
        else:
            visible_length = PARTIAL_EMAIL_ADDRESS_LENGTH
        return f"{local_part[:visible_length]}…{separator}{domain}"

    @property
    def first_name_or_friend(self):
        return self.preferred_name or self.first_name or "Friend"

    @property
    def age(self) -> int | None:
        if self.date_of_birth is None:
            return None
        today = date.today()
        return (
            today.year
            - self.date_of_birth.year
            - ((today.month, today.day) < (self.date_of_birth.month, self.date_of_birth.day))
        )

    def _parse_language_preferences(self) -> list[str]:
        """Return language tags from the browser string, ordered by preference (highest q first)."""
        if not self.language_preferences:
            return []
        entries: list[tuple[str, float]] = []
        for part in self.language_preferences.split(","):
            part = part.strip()
            if not part:
                continue
            if ";q=" in part:
                tag, q_str = part.split(";q=", 1)
                try:
                    q = float(q_str)
                except ValueError:
                    q = 0.0
            else:
                tag, q = part, 1.0
            entries.append((tag.strip(), q))
        entries.sort(key=lambda x: x[1], reverse=True)
        return [tag for tag, _ in entries]

    @property
    def preferred_language(self) -> str:
        languages = self._parse_language_preferences()
        return languages[0] if languages else "en-AU"

    def language_count(self) -> int:
        return len(self._parse_language_preferences())

    @property
    def location(self):
        # Use this for eg showing their location on a map
        return (
            self.home_address
            or self.registered_address
            or self.billing_address
            or self.mailing_address
        )

    @property
    def neighborhood(self) -> str | None:
        """
        This is where the person lives, as precisely as the city, state, postcode and country of
        their location (see ``location``), e.g. "Brunswick, VIC 3056, AU". The street
        lines are left out, so this can be shown to somebody allowed only minimal
        reading of the person.
        """
        address = self.location
        if address is None:
            return None
        state_and_postcode = " ".join(part for part in (address.state, address.postcode) if part)
        parts = [address.city, state_and_postcode, address.country_code]
        return ", ".join(part for part in parts if part) or None

    @property
    def latest_engagement(self):
        return self.engagements.first()  # pylint: disable=no-member


class PersonTag(TaggedItemBase):
    """Explicit through model for Person.tags, carrying a UUID PK for federation support."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    content_object = models.ForeignKey(Person, on_delete=models.CASCADE)
    tag = models.ForeignKey(Tag, related_name="tagged_people", on_delete=models.CASCADE)
    was_authenticated = models.BooleanField(
        default=True,
        verbose_name=_("Was authenticated"),
        help_text=_(
            "Whether this tag was applied as a result of an authenticated action, "
            "rather than an anonymous form submission."
        ),
    )

    class Meta:
        verbose_name = _("tag")
        verbose_name_plural = _("tags")
        db_table = "underground_crm_person_tags"
        unique_together = [("content_object", "tag")]


class PersonGroup(models.Model):
    """Explicit through-model for Person.groups, carrying a UUID PK for federation support."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    person = models.ForeignKey(Person, on_delete=models.CASCADE)
    group = models.ForeignKey("auth.Group", on_delete=models.CASCADE)

    class Meta:
        db_table = "underground_crm_person_groups"
        unique_together = [("person", "group")]


class PersonPermission(models.Model):
    """
    This is the table behind Person.user_permissions: Django's ordinary permissions given to one
    person directly, such as "change_person", which apply to every record of a model. Django's
    ModelBackend reads it. It has nothing to do with ScopedPersonPermission, whose grants are
    stored in PeopleFilterUserPermission and PeopleFilterGroupPermission.

    It is declared here, rather than left to Django, only so that its primary key is a UUID.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    person = models.ForeignKey(Person, on_delete=models.CASCADE)
    permission = models.ForeignKey("auth.Permission", on_delete=models.CASCADE)

    class Meta:
        db_table = "underground_crm_person_user_permissions"
        unique_together = [("person", "permission")]
