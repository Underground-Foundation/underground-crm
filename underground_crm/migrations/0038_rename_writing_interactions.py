from django.db import migrations

FORMER_CODENAME = "writing_interactions"
FORMER_NAME = "Writing interactions with the people matched"
CODENAME = "writing_notes"
NAME = "Writing notes about, and interactions with, the people matched"


def _rename_permission(apps, schema_editor, former_codename: str, codename: str, name: str) -> None:
    Permission = apps.get_model("auth", "Permission")
    Permission.objects.using(schema_editor.connection.alias).filter(
        content_type__app_label="underground_crm",
        content_type__model="peoplefilter",
        codename=former_codename,
    ).update(codename=codename, name=name)


def rename_permission(apps, schema_editor) -> None:
    _rename_permission(apps, schema_editor, FORMER_CODENAME, CODENAME, NAME)


def restore_former_permission(apps, schema_editor) -> None:
    _rename_permission(apps, schema_editor, CODENAME, FORMER_CODENAME, FORMER_NAME)


class Migration(migrations.Migration):
    """
    Renames the permission in place, because the grants refer to its record. Otherwise Django
    would create another permission after migrating, and the grants would stay with the old one.
    """

    dependencies = [
        ("auth", "0012_alter_user_first_name_max_length"),
        ("underground_crm", "0037_alter_historicalperson_is_admin_and_more"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="peoplefilter",
            options={
                "ordering": ["name"],
                "permissions": (
                    ("minimal_reading", "Minimal reading of the people matched"),
                    ("full_reading", "Full reading of the people matched"),
                    (CODENAME, NAME),
                    ("full_writing", "Full writing of the people matched"),
                ),
                "verbose_name": "People filter",
                "verbose_name_plural": "People filters",
            },
        ),
        migrations.RunPython(rename_permission, restore_former_permission),
    ]
