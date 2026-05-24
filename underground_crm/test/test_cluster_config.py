"""
Tests for the division of queued tasks between the default cluster and the email cluster
(see Q_CLUSTER in settings.py), and for the database connection settings that go with it.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _cluster_conf(**environment: str) -> dict:
    """Reads django-q2's resolved configuration in a fresh interpreter, because Conf is
    worked out once, from the environment, when django_q.conf is first imported."""
    script = (
        "import django, json; django.setup(); from django_q.conf import Conf; "
        "print(json.dumps({'cluster_name': Conf.CLUSTER_NAME, 'prefix': Conf.PREFIX, "
        "'timeout': Conf.TIMEOUT, 'retry': Conf.RETRY}))"
    )
    env = {**os.environ, **environment}
    env.setdefault("DJANGO_SETTINGS_MODULE", "underground_crm.settings")
    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        check=True,
        cwd=_PROJECT_ROOT,
        env=env,
        text=True,
    )
    return json.loads(completed.stdout.strip().splitlines()[-1])


class ClusterConfigurationTest(SimpleTestCase):
    def test_email_cluster_takes_its_own_queue(self):
        default = _cluster_conf(Q_CLUSTER_NAME="")
        email = _cluster_conf(Q_CLUSTER_NAME="email")

        self.assertEqual(default["cluster_name"], "underground_crm")
        self.assertEqual(
            email["cluster_name"],
            "email",
            'Tasks queued with cluster="email" go to the queue of this name, so a worker '
            "started with Q_CLUSTER_NAME=email must be the one reading it.",
        )

    def test_both_clusters_sign_tasks_with_the_same_prefix(self):
        self.assertEqual(
            _cluster_conf(Q_CLUSTER_NAME="email")["prefix"],
            _cluster_conf(Q_CLUSTER_NAME="")["prefix"],
            "A cluster cannot read a task that another cluster signed with a different prefix.",
        )

    def test_email_cluster_keeps_the_task_timeout(self):
        email = _cluster_conf(Q_CLUSTER_NAME="email")

        self.assertEqual(email["timeout"], settings.Q_CLUSTER["timeout"])
        self.assertLessEqual(email["timeout"], email["retry"])


class DatabaseConnectionTest(SimpleTestCase):
    def setUp(self):
        if "postgresql" not in settings.DATABASES["default"]["ENGINE"]:
            self.skipTest("Connection reuse is only configured for PostgreSQL.")

    def test_connections_are_reused(self):
        self.assertGreater(settings.DATABASES["default"]["CONN_MAX_AGE"], 0)

    def test_reused_connections_are_checked(self):
        self.assertTrue(settings.DATABASES["default"]["CONN_HEALTH_CHECKS"])
