from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from projects.services import create_project
from tasks.services import create_task
from workspaces.services import create_workspace


class TaskHistoryRegressionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="history_owner")
        cls.workspace = create_workspace(owner=cls.owner, name="History Workspace")
        cls.project = create_project(
            workspace=cls.workspace, name="History Project", description="", created_by=cls.owner
        )
        cls.task = create_task(
            project=cls.project, title="Find me", description="", created_by=cls.owner,
            priority="medium", due_date=None, assignee=None,
        )
        cls.list_url = reverse("project-task-list", kwargs={
            "workspace_slug": cls.workspace.slug, "project_slug": cls.project.slug,
        })

    def test_history_restore_always_renders_full_page_with_filters_and_navigation(self):
        self.client.force_login(self.owner)
        for target in (None, "task-list-container", "tasks-view-container"):
            with self.subTest(target=target):
                headers = {"HX-Request": "true", "HX-History-Restore-Request": "true"}
                if target:
                    headers["HX-Target"] = target
                response = self.client.get(self.list_url, {"search": "Find"}, headers=headers)
                self.assertTemplateUsed(response, "tasks/task_list.html")
                self.assertTemplateUsed(response, "base.html")
                self.assertContains(response, '<form id="task-filter-form"')
                self.assertContains(response, '<body')
                self.assertContains(response, 'value="Find"')
                self.assertContains(response, "Find me")
                self.assertContains(response, 'class="navbar-brand')

    def test_history_restore_session_expiry_uses_full_navigation(self):
        response = self.client.get(self.list_url, headers={
            "HX-Request": "true", "HX-History-Restore-Request": "true",
        })
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.headers["Location"])
        self.assertIn(self.list_url, response.headers["Location"])
        self.assertNotIn("HX-Redirect", response.headers)

    def test_ordinary_htmx_reads_are_still_fragments(self):
        self.client.force_login(self.owner)
        for target, template in (
            ("tasks-view-container", "tasks/partials/tasks_view_container.html"),
            ("task-list-container", "tasks/partials/task_list_container.html"),
        ):
            with self.subTest(target=target):
                response = self.client.get(self.list_url, headers={
                    "HX-Request": "true", "HX-Target": target,
                })
                self.assertTemplateUsed(response, template)
                self.assertTemplateNotUsed(response, "base.html")
                self.assertNotContains(response, '<body')

    def test_status_dropdown_exposes_one_visible_checkmark_per_instance(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.list_url)
        self.assertContains(response, 'class="task-status-checkmark"', count=2)
        self.assertContains(response, 'class="task-status-checkmark d-none"', count=4)
