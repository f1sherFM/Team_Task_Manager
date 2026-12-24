"""Regressions for bulk API serialization and initial-status creation."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from activity.models import ActivityLog
from api.serializers import TaskBulkUpdateSerializer
from projects.services import create_project
from tasks.models import Task, TaskStatus
from tasks.services import add_checklist_item, create_task, create_task_tag
from workspaces.models import Membership, MembershipRole
from workspaces.services import create_workspace

User = get_user_model()


class TaskAPIReleaseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="bulk_owner")
        cls.member = User.objects.create_user(username="bulk_member")
        cls.workspace = create_workspace(owner=cls.owner, name="Bulk release")
        Membership.objects.create(
            workspace=cls.workspace, user=cls.member, role=MembershipRole.MEMBER
        )
        cls.project = create_project(
            workspace=cls.workspace, name="Nested tasks", description="", created_by=cls.owner
        )
        cls.tag = create_task_tag(workspace=cls.workspace, name="Regression", actor=cls.owner)
        cls.tasks = []
        for number in range(1, 5):
            task = create_task(
                project=cls.project,
                title=f"Task {number}",
                description="",
                priority="medium",
                due_date=None,
                assignee=cls.member,
                created_by=cls.owner,
                tags=[cls.tag],
            )
            add_checklist_item(task=task, text=f"Checklist {number}", actor=cls.owner)
            cls.tasks.append(task)

    def setUp(self):
        self.client = APIClient()

    def test_bulk_endpoint_serializes_fresh_rows_without_per_task_queries(self):
        self.client.force_authenticate(self.owner)
        original = TaskBulkUpdateSerializer.to_representation

        def assert_no_queries_per_response(serializer, payload):
            with self.assertNumQueries(0):
                return original(serializer, payload)

        with patch.object(
            TaskBulkUpdateSerializer,
            "to_representation",
            autospec=True,
            side_effect=assert_no_queries_per_response,
        ) as representation:
            response = self.client.post(
                "/api/tasks/bulk-update/",
                {
                    "workspace_slug": self.workspace.slug,
                    "project_slug": self.project.slug,
                    "task_slugs": [task.slug for task in self.tasks],
                    "status": TaskStatus.DONE,
                },
                format="json",
            )
        representation.assert_called_once()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["updated_count"], len(self.tasks))
        self.assertEqual(
            [row["slug"] for row in response.data["tasks"]], [task.slug for task in self.tasks]
        )
        for number, row in enumerate(response.data["tasks"], start=1):
            self.assertEqual(row["status"], TaskStatus.DONE)
            self.assertEqual(row["project"], self.project.slug)
            self.assertEqual(row["created_by"], self.owner.username)
            self.assertEqual(row["assignee"], self.member.username)
            self.assertEqual(row["tags"][0]["workspace"], self.workspace.slug)
            self.assertEqual(row["checklist_items"][0]["text"], f"Checklist {number}")

    def _create_with_status(self, *, actor, title, status):
        self.client.force_authenticate(actor)
        return self.client.post(
            "/api/tasks/",
            {
                "workspace_slug": self.workspace.slug,
                "project_slug": self.project.slug,
                "title": title,
                "priority": "medium",
                "status": status,
            },
            format="json",
        )

    def test_initial_status_is_persisted_and_audited_via_create_api(self):
        response = self._create_with_status(
            actor=self.owner, title="Initial progress", status=TaskStatus.IN_PROGRESS
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["status"], TaskStatus.IN_PROGRESS)
        task = Task.objects.get(project=self.project, title="Initial progress")
        self.assertEqual(task.status, TaskStatus.IN_PROGRESS)
        log = ActivityLog.objects.get(
            workspace=self.workspace, target_id=str(task.pk), action="task_status_changed"
        )
        self.assertEqual(log.metadata, {"previous_status": TaskStatus.TODO, "status": task.status})

    def test_member_denied_initial_status_does_not_create_task_or_audit(self):
        before = ActivityLog.objects.filter(workspace=self.workspace).count()
        response = self._create_with_status(
            actor=self.member, title="Denied initial progress", status=TaskStatus.DONE
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Status change requires admin access", response.data["detail"])
        self.assertFalse(Task.objects.filter(project=self.project, title="Denied initial progress"))
        self.assertEqual(ActivityLog.objects.filter(workspace=self.workspace).count(), before)
