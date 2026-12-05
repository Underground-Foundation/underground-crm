"""
This module declares ScopedPersonPermission on its own, without importing any model, so that both
the models and people_permissions.py can import it.
"""

import enum


class ScopedPersonPermission(enum.StrEnum):
    """
    These are the permissions that somebody may hold over a person, granted on a PeopleFilter.
    Each value is the codename of a Django permission declared on PeopleFilter. See
    people_permissions.py for what each one allows. FULL_WRITING implies FULL_READING.

    This is unrelated to models.person.PersonPermission, the table that stores which of
    Django's ordinary permissions a person holds directly.
    """

    MINIMAL_READING = (
        "minimal_reading"  # Enough for making phone calls, but not revealing email addresses
    )
    FULL_READING = "full_reading"
    WRITING_NOTES = "writing_notes"  # Adding notes, and recording the outcome of a call/interaction
    FULL_WRITING = "full_writing"
