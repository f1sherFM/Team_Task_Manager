from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from activity.models import ActivityLog
from projects.services import create_project
from tasks.models import Task, TaskStatus
from tasks.services import create_task
from workspaces.models import Membership, MembershipRole
from workspaces.services import create_workspace


class QuickCreatePermissionReleaseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.owner = User.objects.create_user(username="quick-owner")
        cls.member = User.objects.create_user(username="quick-member")
        cls.workspace = create_workspace(name="Quick workspace", owner=cls.owner)
        Membership.objects.create(
            workspace=cls.workspace, user=cls.member, role=MembershipRole.MEMBER
        )
        cls.project = create_project(
            workspace=cls.workspace,
            name="Quick project",
            description="",
            created_by=cls.owner,
        )
        cls.url = reverse(
            "kanban-task-quick-create",
            kwargs={"workspace_slug": cls.workspace.slug, "project_slug": cls.project.slug},
        )

    def test_denial_uses_authoritative_service_and_preserves_http_status(self):
        self.client.force_login(self.member)
        for headers in ({}, {"HX-Request": "true"}):
            with (
                self.subTest(headers=headers),
                patch("tasks.views.create_task", wraps=create_task) as service,
            ):
                before = ActivityLog.objects.count()
                response = self.client.post(
                    self.url, {"title": "Forbidden", "status": TaskStatus.DONE}, headers=headers
                )
                self.assertEqual(response.status_code, 403)
                service.assert_called_once()
                self.assertFalse(Task.objects.filter(title="Forbidden").exists())
                self.assertEqual(ActivityLog.objects.count(), before)

    def test_success_reflects_centralized_status_permissions(self):
        for actor, status, card_class in (
            (self.member, TaskStatus.TODO, "kanban-card-disabled"),
            (self.owner, TaskStatus.DONE, "kanban-card-draggable"),
        ):
            with self.subTest(actor=actor):
                self.client.force_login(actor)
                response = self.client.post(
                    self.url,
                    {"title": f"Task of {actor.username}", "status": status},
                    headers={"HX-Request": "true"},
                )
                self.assertContains(response, card_class)
                self.assertEqual(response.headers.get("X-TTM-Task-Created"), "true")
                self.assertEqual(
                    Task.objects.get(title=f"Task of {actor.username}").status, status
                )
