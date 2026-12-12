from allauth.account.adapter import DefaultAccountAdapter
from django.contrib.auth.base_user import AbstractBaseUser


class PersonAccountAdapter(DefaultAccountAdapter):
    """
    Bridges allauth's account flow to the Person model.
    https://docs.allauth.org/en/latest/account/adapter.html

    allauth sets a password (when a password is changed, reset or set for the first time) with
    an ordinary save of the whole person. This adapter saves the password field alone, by naming
    that field in update_fields. The history of people leaves the password out, so
    TrackedChangeHistoricalRecords can tell from update_fields alone, without reading the
    database, that the save has nothing to record.
    """

    def set_password(self, user: AbstractBaseUser, password: str) -> None:
        user.set_password(password)
        user.save(update_fields=["password"])
