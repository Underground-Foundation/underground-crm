import importlib

import django.test
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connection
from guardian.shortcuts import assign_perm

from underground_crm import people_permissions
from underground_crm.models import PeopleFilter
from underground_crm.scoped_person_permission import ScopedPersonPermission

# A module whose name starts with a digit cannot be imported with an import statement.
migration = importlib.import_module("underground_crm.migrations.0038_rename_writing_interactions")
relabeling = importlib.import_module("underground_crm.migrations.0039_relabel_writing_notes")

Person = get_user_model()


class RenamingWritingInteractionsTest(django.test.TestCase):
    """A grant made before the permission was renamed should keep working afterwards."""

    def test_a_grant_survives_the_renaming_in_both_directions(self) -> None:
        volunteer = Person.objects.create_user(email="aroha.ngata@example.com", is_staff=True)
        resident = Person.objects.create_user(email="liam.obrien@example.com", first_name="Liam")
        people_filter = PeopleFilter.objects.create(
            name="Named Liam",
            criteria={
                "logic": "AND",
                "rules": [
                    {"field": "first_name", "operator": "exact", "value": resident.first_name}
                ],
            },
        )
        qualified_codename = (
            f"{people_permissions.APP_LABEL}.{ScopedPersonPermission.WRITING_NOTES}"
        )
        assign_perm(qualified_codename, volunteer, people_filter)
        permission = Permission.objects.get(codename=ScopedPersonPermission.WRITING_NOTES)

        # The editor is not entered as a context, because SQLite forbids that in a transaction.
        schema_editor = connection.schema_editor()
        migration.restore_former_permission(apps, schema_editor)
        former = Permission.objects.get(pk=permission.pk)
        self.assertEqual(
            (former.codename, former.name), (migration.FORMER_CODENAME, migration.FORMER_NAME)
        )

        migration.rename_permission(apps, schema_editor)
        renamed = Permission.objects.get(pk=permission.pk)
        self.assertEqual((renamed.codename, renamed.name), (permission.codename, migration.NAME))

        people_permissions.get_filters_granted_to_user.cache_clear()
        self.assertTrue(
            Person.objects.get(pk=volunteer.pk).has_perm(qualified_codename, resident),
            "The grant refers to the permission's record, which was renamed in place.",
        )


class RelabelingWritingNotesTest(django.test.TestCase):
    """The label that staff see should change in a database that already has the permission."""

    def test_the_stored_label_follows_the_model_in_both_directions(self) -> None:
        label_in_model = dict(PeopleFilter._meta.permissions)[ScopedPersonPermission.WRITING_NOTES]
        permission = Permission.objects.get(codename=ScopedPersonPermission.WRITING_NOTES)
        # The editor is not entered as a context, because SQLite forbids that in a transaction.
        schema_editor = connection.schema_editor()

        relabeling.restore_former_label(apps, schema_editor)
        self.assertEqual(Permission.objects.get(pk=permission.pk).name, relabeling.FORMER_NAME)

        relabeling.relabel_permission(apps, schema_editor)
        self.assertEqual(
            Permission.objects.get(pk=permission.pk).name,
            str(label_in_model),
            "The migration should store the label that the model declares.",
        )
