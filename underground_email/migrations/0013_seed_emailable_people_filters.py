from django.db import migrations

# The CSV import gives this suffix to the synthetic address of anybody who had no
# email address, and nothing sent there can be delivered.
from underground_crm.management.commands.import_people_csv import PLACEHOLDER_EMAIL_SUFFIX
from underground_crm.models.filter import (
    EMBEDDED_FILTER_FIELD,
    LOGIC_ALL,
    LOGIC_NONE,
)

EMAILABLE_ADDRESSES_FILTER_NAME = "Emailable addresses"
EMAILABLE_LIVING_SUPPORTERS_FILTER_NAME = "Emailable living supporters"
EMAILABLE_ADDRESSES_DESCRIPTION = (
    "People with a real email address who have not unsubscribed and whose account is active."
)

# A "NONE" group matches the people who match none of its rules, which is how a
# filter says "does not contain".
EMAILABLE_ADDRESSES_CRITERIA = {
    "logic": LOGIC_ALL,
    "rules": [
        {"field": "unsubscribed_at", "operator": "isnull"},
        {"field": "is_active", "operator": "true"},
        {"field": "email", "operator": "not_isnull"},
        {
            "logic": LOGIC_NONE,
            "rules": [
                {
                    "field": "email",
                    "operator": "icontains",
                    "value": PLACEHOLDER_EMAIL_SUFFIX,
                },
            ],
        },
    ],
}


def emailable_living_supporters_criteria(emailable_addresses_filter_id: str) -> dict:
    return {
        "logic": LOGIC_ALL,
        "rules": [
            {
                "field": EMBEDDED_FILTER_FIELD,
                "operator": "matches",
                "value": emailable_addresses_filter_id,
            },
            {"field": "is_deceased", "operator": "false"},
            {"field": "is_supporter", "operator": "true"},
        ],
    }


def create_emailable_filters(apps, schema_editor) -> None:
    PeopleFilter = apps.get_model("underground_crm", "PeopleFilter")
    emailable_addresses, _created = PeopleFilter.objects.get_or_create(
        name=EMAILABLE_ADDRESSES_FILTER_NAME,
        defaults={
            "description": EMAILABLE_ADDRESSES_DESCRIPTION,
            "criteria": EMAILABLE_ADDRESSES_CRITERIA,
        },
    )
    PeopleFilter.objects.get_or_create(
        name=EMAILABLE_LIVING_SUPPORTERS_FILTER_NAME,
        defaults={
            "description": (
                "Supporters matching “Emailable addresses” who are believed to be alive."
            ),
            "criteria": emailable_living_supporters_criteria(str(emailable_addresses.pk)),
        },
    )


def delete_emailable_filters(apps, schema_editor) -> None:
    PeopleFilter = apps.get_model("underground_crm", "PeopleFilter")
    PeopleFilter.objects.filter(
        name__in=[EMAILABLE_ADDRESSES_FILTER_NAME, EMAILABLE_LIVING_SUPPORTERS_FILTER_NAME]
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("underground_email", "0012_emailcampaign_site_alter_emailcampaign_body"),
        ("underground_crm", "0027_alter_peoplefilter_criteria_help_text"),
    ]

    operations = [
        migrations.RunPython(create_emailable_filters, delete_emailable_filters),
    ]
