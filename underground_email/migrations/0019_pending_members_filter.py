import importlib

from django.db import migrations

from underground_crm.models.filter import (
    EMBEDDED_FILTER_FIELD,
    LOGIC_ALL,
    MEMBERSHIP_ANY_TYPE,
    MEMBERSHIP_AWAITING_APPROVAL_OPERATOR,
    MEMBERSHIP_FIELD,
)

# A module whose name starts with a digit cannot be imported with an import statement.
seed_migration = importlib.import_module(
    "underground_email.migrations.0013_seed_emailable_people_filters"
)

PENDING_MEMBERS_FILTER_NAME = "Pending members"
PENDING_MEMBERS_DESCRIPTION = "People with pending memberships"


def build_pending_members_criteria(emailable_addresses_filter_id: str) -> dict:
    """
    Return the criteria of people whose membership of any type awaits approval, meaning
    that it has neither expired nor been suspended, and who match the given filter.
    """
    return {
        "logic": LOGIC_ALL,
        "rules": [
            {
                "field": MEMBERSHIP_FIELD,
                "operator": MEMBERSHIP_AWAITING_APPROVAL_OPERATOR,
                "value": MEMBERSHIP_ANY_TYPE,
            },
            {
                "field": EMBEDDED_FILTER_FIELD,
                "operator": "matches",
                "value": emailable_addresses_filter_id,
            },
        ],
    }


def create_pending_members_filter(apps, schema_editor) -> None:
    PeopleFilter = apps.get_model("underground_crm", "PeopleFilter")
    emailable_addresses = PeopleFilter.objects.filter(
        name=seed_migration.EMAILABLE_ADDRESSES_FILTER_NAME
    ).first()
    # A filter that an administrator has deleted or renamed is no longer the seeded one, so
    # without it there is nothing to embed, and "Pending members" is not created ✅.
    if emailable_addresses is None:
        return
    PeopleFilter.objects.get_or_create(
        name=PENDING_MEMBERS_FILTER_NAME,
        defaults={
            "description": PENDING_MEMBERS_DESCRIPTION,
            "criteria": build_pending_members_criteria(str(emailable_addresses.pk)),
        },
    )


class Migration(migrations.Migration):

    dependencies = [
        ("underground_email", "0018_create_subscription_pages"),
    ]

    operations = [
        # Nothing is deleted when this is reversed, since the filter may have existed before
        # this migration, or have been edited or granted permissions on since.
        migrations.RunPython(create_pending_members_filter, migrations.RunPython.noop),
    ]
