from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class UndergroundPaymentsConfig(AppConfig):
    default_auto_field = "underground_crm.fields.UUIDAutoField"
    name = "underground_payments"
    verbose_name = _("Underground Payments")
