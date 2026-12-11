from django.apps import AppConfig


class UndergroundEmailConfig(AppConfig):
    default_auto_field = "underground_crm.fields.UUIDAutoField"
    name = "underground_email"
    verbose_name = "Underground Email"
