"""
django-simple-history writes a version of a record on every save, even one that changes nothing
that the history keeps. This writes a version only when a field that the history keeps has
changed.
"""

from django.db import models
from simple_history.models import HistoricalRecords


class TrackedChangeHistoricalRecords(HistoricalRecords):
    """
    This is HistoricalRecords, except that saving a record without changing any field that the
    history keeps writes no version. A save that changes only excluded fields, such as one that
    records a login, therefore leaves the history alone.

    A save that names its fields (update_fields) is judged by those names alone, without reading
    the database: such a save writes a version only if update_fields includes a field that the
    history keeps. Any other save is compared with the latest version.
    """

    def get_compared_fields(self, model: type[models.Model]) -> list[models.Field]:
        # A field that is set automatically on every save (auto_now) changes even when nothing
        # else does, so comparing that field would make every save look like a change.
        return [
            field
            for field in model._meta.concrete_fields
            if field.name not in self.excluded_fields and not getattr(field, "auto_now", False)
        ]

    def has_tracked_change(self, instance: models.Model, using: str | None) -> bool:
        latest_version = getattr(instance, self.manager_name).using(using).first()
        if latest_version is None:
            return True
        # Values are compared as they would be stored, because the same value can take different
        # forms: an empty image is a FieldFile without a name on the record, but "" in the history.
        return any(
            field.get_prep_value(getattr(instance, field.attname))
            != field.get_prep_value(getattr(latest_version, field.attname))
            for field in self.get_compared_fields(type(instance))
        )

    def names_a_compared_field(self, model: type[models.Model], field_names) -> bool:
        compared = {field.name for field in self.get_compared_fields(model)} | {
            field.attname for field in self.get_compared_fields(model)
        }
        return any(name in compared for name in field_names)

    def post_save(self, instance, created, using=None, update_fields=None, **kwargs):
        if not created:
            if update_fields is not None:
                if not self.names_a_compared_field(type(instance), update_fields):
                    return
            elif not self.has_tracked_change(instance, using):
                return
        super().post_save(instance, created, using=using, update_fields=update_fields, **kwargs)
