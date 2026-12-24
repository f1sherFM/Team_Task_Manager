"""Regression: nested checklist reads must not prefetch entire checklists."""

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from projects.services import create_project
from tasks.models import TaskChecklistItem
from tasks.services import create_task
from workspaces.services import create_workspace

User = get_user_model()


class ChecklistParentQueryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="checklist_query_owner")
        cls.workspace = create_workspace(owner=cls.owner, name="Checklist query workspace")
        cls.project = create_project(
            workspace=cls.workspace, name="Query project", description="", created_by=cls.owner
        )
        cls.task = create_task(
            project=cls.project,
            title="Large checklist",
            description="",
            priority="medium",
            due_date=None,
            assignee=None,
            created_by=cls.owner,
        )
        cls.items = TaskChecklistItem.objects.bulk_create(
            [TaskChecklistItem(task=cls.task, text=f"Item {i}", position=i) for i in range(25)]
        )
        cls.task_url = (
            f"/api/workspaces/{cls.workspace.slug}/projects/{cls.project.slug}/"
            f"tasks/{cls.task.slug}/"
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def _checklist_selects(self, url):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url)
        selects = [
            entry["sql"]
            for entry in queries.captured_queries
            if 'FROM "tasks_taskchecklistitem"' in entry["sql"]
            and "COUNT(" not in entry["sql"].upper()
        ]
        return response, selects

    def test_list_reads_one_bounded_page_not_entire_checklist(self):
        response, selects = self._checklist_selects(f"{self.task_url}checklist/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 25)
        self.assertEqual(len(response.data["results"]), 20)
        self.assertEqual(len(selects), 1, selects)
        self.assertIn("LIMIT 20", selects[0].upper())

    def test_item_read_does_not_load_its_siblings(self):
        response, selects = self._checklist_selects(
            f"{self.task_url}checklist/{self.items[0].id}/"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], self.items[0].id)
        self.assertEqual(len(selects), 1, selects)
        self.assertIn('"tasks_taskchecklistitem"."id" =', selects[0])

    def test_full_task_read_still_includes_entire_checklist(self):
        response, selects = self._checklist_selects(self.task_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["checklist_items"]), 25)
        self.assertEqual(len(selects), 1, selects)
