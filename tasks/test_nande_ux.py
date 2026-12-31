"""NANDE 2.0 UI regression coverage with real Django routes and permissions."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from projects.services import create_project
from tasks.models import Task
from tasks.services import add_checklist_item, archive_task, create_task
from workspaces.services import create_workspace


class NandeUXTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.owner = User.objects.create_user("nance-owner")
        cls.outsider = User.objects.create_user("outsider")
        cls.workspace = create_workspace(owner=cls.owner, name="UX workspace")
        cls.project = create_project(
            workspace=cls.workspace, name="UX project", description="", created_by=cls.owner
        )
        cls.task = create_task(
            project=cls.project,
            title="Past work",
            description="",
            priority="high",
            due_date=timezone.localdate() - timedelta(days=1),
            assignee=None,
            created_by=cls.owner,
        )
        cls.project_args = {"workspace_slug": cls.workspace.slug, "project_slug": cls.project.slug}
        cls.list_url = reverse("project-task-list", kwargs=cls.project_args)
        cls.detail_url = reverse(
            "task-detail", kwargs={**cls.project_args, "task_slug": cls.task.slug}
        )

    def test_dashboard_links_to_work_and_respects_membership(self):
        self.client.force_login(self.owner)
        response = self.client.get("/")
        self.assertContains(response, f'href="{self.detail_url}"')
        self.assertContains(response, f'href="{self.list_url}"')
        self.assertContains(response, "Needs attention")
        self.assertContains(response, 'id="main-content"')
        self.assertContains(response, 'href="#main-content"')
        self.client.force_login(self.outsider)
        response = self.client.get("/")
        self.assertNotContains(response, self.task.title)
        self.assertNotContains(response, self.project.name)
        self.client.logout()
        self.assertNotContains(self.client.get("/"), self.workspace.name)

    def test_single_create_panel_and_filtered_result_count_in_fragments(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.list_url)
        self.assertContains(response, 'id="task-create-panel"', count=1)
        self.assertContains(response, 'id="task-create-form"', count=1)
        self.assertContains(response, 'aria-pressed="true"')
        self.assertContains(response, "1 task found")
        self.assertContains(response, 'for="task-filter-status"')
        self.assertContains(response, "Apply filters")
        response = self.client.get(
            self.list_url,
            {"search": "No match"},
            headers={"HX-Request": "true", "HX-Target": "tasks-view-container"},
        )
        self.assertContains(response, "0 tasks found")
        self.assertContains(response, 'id="task-create-form"', count=1)
        self.assertNotContains(response, self.task.title)

    def test_validation_reopens_create_panel_and_retains_description(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            self.list_url, {"title": "", "description": "My unsaved draft", "priority": "high"}
        )
        self.assertContains(response, 'class="ttm-create-panel" open')
        self.assertContains(response, "My unsaved draft")
        self.assertContains(response, 'role="alert"')
        self.assertEqual(Task.objects.filter(project=self.project).count(), 1)

    def test_native_status_post_respects_actual_identity(self):
        self.client.force_login(self.owner)
        status_url = reverse(
            "task-status-update", kwargs={**self.project_args, "task_slug": self.task.slug}
        )
        response = self.client.post(status_url, {"status": "done", "task_id": str(self.task.pk)})
        self.assertRedirects(response, self.detail_url)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "done")

    def test_checklist_progress_and_archived_deadline_in_both_card_views(self):
        self.client.force_login(self.owner)
        add_checklist_item(task=self.task, text="Ready", actor=self.owner, is_completed=True)
        add_checklist_item(task=self.task, text="Pending", actor=self.owner)
        response = self.client.get(self.list_url)
        self.assertContains(response, "Checklist 1/2", count=2)
        self.assertContains(response, "Overdue ·", count=2)
        archive_task(task=self.task, actor=self.owner)
        response = self.client.get(self.list_url, {"is_archived": "1"})
        self.assertNotContains(response, "Overdue ·")
        self.assertNotContains(response, 'title="Due date (Overdue!)"')
