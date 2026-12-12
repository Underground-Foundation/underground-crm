"""
This finds the database queries that read or write the history of people, so that a test can
show that some save needed none.
"""

from collections.abc import Callable

from django.db import connection
from django.test.utils import CaptureQueriesContext
from simple_history.utils import get_history_model_for_model

from underground_crm.models import Person


def get_history_queries(action: Callable[[], object]) -> list[str]:
    """Perform the action, and return the SQL of each query that the action made of the history of people."""
    history_table = get_history_model_for_model(Person)._meta.db_table
    with CaptureQueriesContext(connection) as queries:
        action()
    return [query["sql"] for query in queries if history_table in query["sql"]]
