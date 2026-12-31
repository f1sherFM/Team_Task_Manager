from types import SimpleNamespace
from unittest.mock import patch

from django.db import OperationalError
from django.db.migrations.exceptions import NodeNotFoundError
from django.test import TestCase


class ReadinessFailureTests(TestCase):
    def test_database_down_skips_migrations_and_does_not_change_liveness(self):
        with (
            patch(
                "django.db.backends.base.base.BaseDatabaseWrapper.cursor",
                side_effect=OperationalError("sensitive connection detail"),
            ),
            patch("core.health.MigrationExecutor") as executor,
        ):
            r = self.client.get("/readyz/")
            self.assertEqual(r.status_code, 503)
            self.assertEqual(
                r.json(),
                {
                    "status": "error",
                    "checks": {
                        "database": {"status": "unavailable"},
                        "migrations": {"status": "skipped"},
                    },
                },
            )
            executor.assert_not_called()
            self.assertEqual(self.client.get("/healthz/").json(), {"status": "ok"})

    def test_unavailable_graph_and_pending_plan_have_distinct_503_payloads(self):
        for exc in [
            NodeNotFoundError("sensitive graph detail", ("tasks", "missing")),
            OperationalError("private"),
        ]:
            with (
                self.subTest(exc=type(exc)),
                patch("core.health.MigrationExecutor", side_effect=exc),
            ):
                r = self.client.get("/readyz/")
                self.assertEqual(r.status_code, 503)
                self.assertEqual(
                    r.json()["checks"],
                    {"database": {"status": "ok"}, "migrations": {"status": "unavailable"}},
                )
        with patch(
            "core.health.MigrationExecutor.migration_plan",
            return_value=[(SimpleNamespace(app_label="tasks", name="example"), False)],
        ):
            r = self.client.get("/readyz/")
            self.assertEqual(r.status_code, 503)
            self.assertEqual(
                r.json()["checks"]["migrations"],
                {"status": "out_of_date", "pending_migrations": ["tasks.example"]},
            )
