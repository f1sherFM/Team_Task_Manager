import shutil
import subprocess
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from activity.models import ActivityLog
from core.exceptions import DomainError
from projects.services import create_project
from tasks.models import Task
from tasks.services import create_task, delete_task
from workspaces.services import create_workspace


class HtmxReleaseRegressionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(
            username="release_htmx", password="ReleasePassword123!"
        )
        cls.workspace = create_workspace(owner=cls.owner, name="Release Workspace")
        cls.project = create_project(
            workspace=cls.workspace, name="Release Project", description="", created_by=cls.owner
        )
        cls.task = create_task(
            project=cls.project,
            title="Existing task",
            description="",
            priority="medium",
            due_date=None,
            assignee=None,
            created_by=cls.owner,
        )
        project_kwargs = {"workspace_slug": cls.workspace.slug, "project_slug": cls.project.slug}
        task_kwargs = {**project_kwargs, "task_slug": cls.task.slug}
        cls.list_url = reverse("project-task-list", kwargs=project_kwargs)
        cls.quick_url = reverse("kanban-task-quick-create", kwargs=project_kwargs)
        cls.status_url = reverse("task-status-update", kwargs=task_kwargs)
        cls.detail_url = reverse("task-detail", kwargs=task_kwargs)

    def _login_next(self, response):
        self.assertEqual(response.status_code, 200)
        parts = urlsplit(response.headers["HX-Redirect"])
        self.assertEqual(parts.path, reverse("login"))
        self.assertNotIn("X-TTM-Task-Created", response.headers)
        return parse_qs(parts.query)["next"][0]

    def test_expired_quick_create_returns_to_board_then_login_works(self):
        next_page = self.list_url + "?status=todo&search=Existing"
        response = self.client.post(
            self.quick_url,
            {"title": "Unsaved title", "status": "todo"},
            headers={"HX-Request": "true", "HX-Current-URL": "http://testserver" + next_page},
        )
        self.assertEqual(self._login_next(response), next_page)
        self.assertFalse(Task.objects.filter(title="Unsaved title").exists())
        login_response = self.client.post(
            response.headers["HX-Redirect"],
            {"username": self.owner.username, "password": "ReleasePassword123!", "next": next_page},
            follow=True,
        )
        self.assertEqual(login_response.status_code, 200)
        self.assertContains(login_response, "Existing task")

    def test_expired_status_and_quick_create_reject_invalid_next(self):
        cases = (
            (self.status_url, "https://evil.example/", self.detail_url),
            (self.quick_url, "//evil.example/", self.list_url),
            (self.quick_url, self.quick_url, self.list_url),
            (self.status_url, "http://testserver" + self.status_url, self.detail_url),
            (self.status_url, "", self.detail_url),
        )
        for action_url, current_url, expected in cases:
            with self.subTest(current_url=current_url):
                response = self.client.post(
                    action_url,
                    {"status": "done", "title": "Must not be submitted"},
                    headers={"HX-Request": "true", "HX-Current-URL": current_url},
                )
                self.assertEqual(self._login_next(response), expected)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "todo")
        self.assertFalse(Task.objects.filter(title="Must not be submitted").exists())

    def test_quick_create_acknowledges_visible_and_filtered_commits_only(self):
        self.client.force_login(self.owner)
        headers = {"HX-Request": "true"}
        hidden = self.client.post(
            self.quick_url,
            {"title": "Hidden todo", "status": "todo", "filter_status": "done"},
            headers=headers,
        )
        self.assertEqual(hidden.status_code, 200)
        self.assertEqual(hidden.content, b"")
        self.assertEqual(hidden.headers.get("X-TTM-Task-Created"), "true")
        self.assertTrue(Task.objects.filter(title="Hidden todo", status="todo").exists())
        visible = self.client.post(
            self.quick_url,
            {"title": "Visible todo", "status": "todo", "filter_status": "todo"},
            headers=headers,
        )
        self.assertContains(visible, "Visible todo")
        self.assertEqual(visible.headers.get("X-TTM-Task-Created"), "true")
        self.assertNotContains(visible, 'id="kanban-empty-todo"')
        invalid = self.client.post(self.quick_url, {"title": ""}, headers=headers)
        self.assertEqual(invalid.status_code, 400)
        self.assertNotIn("X-TTM-Task-Created", invalid.headers)

    def test_board_and_list_status_controls_have_separate_ids(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.list_url)
        self.assertContains(response, 'id="task-create-form"', count=1)
        for status_context in ("board", "list"):
            self.assertContains(
                response, f'id="task-status-{status_context}-{self.task.id}"', count=1
            )
            self.assertContains(
                response, f'id="task-status-spinner-{status_context}-{self.task.id}"', count=1
            )
            self.assertContains(
                response, f'hx-target="#task-status-{status_context}-{self.task.id}"', count=3
            )
            self.assertContains(
                response, f'hx-sync="#task-status-{status_context}-{self.task.id}:drop"', count=3
            )
        self.assertContains(response, f'data-ttm-status-task="{self.task.id}"', count=6)
        response = self.client.post(
            self.status_url,
            {"status": "done", "status_context": "board"},
            headers={"HX-Request": "true"},
        )
        self.assertContains(response, f'id="task-status-board-{self.task.id}"')
        self.assertNotContains(response, f'id="task-status-list-{self.task.id}"')

    def test_stale_drag_identity_never_mutates_resolved_task_or_log(self):
        self.client.force_login(self.owner)
        other = create_task(
            project=self.project, title="Other task", description="", priority="medium",
            due_date=None, assignee=None, created_by=self.owner,
        )
        log_count = ActivityLog.objects.count()
        for task_id, expected in ((None, 400), (other.pk, 409), ("invalid", 409)):
            with self.subTest(task_id=task_id):
                data = {"status": "done"}
                if task_id is not None:
                    data["task_id"] = task_id
                response = self.client.post(
                    self.status_url, data, headers={"X-TTM-Kanban-Drag": "true"}
                )
                self.assertEqual(response.status_code, expected)
        self.task.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual((self.task.status, other.status), ("todo", "todo"))
        self.assertEqual(ActivityLog.objects.count(), log_count)
        correct = self.client.post(
            self.status_url, {"status": "done", "task_id": self.task.pk},
            headers={"X-TTM-Kanban-Drag": "true"},
        )
        self.assertEqual(correct.status_code, 200)
        self.assertEqual(correct.json()["task_id"], self.task.pk)
        self.assertEqual(correct.json()["status"], "done")

    def test_concurrent_disappearance_after_url_resolution_is_conflict(self):
        self.client.force_login(self.owner)
        log_count = ActivityLog.objects.count()
        for error_msg in ("Task no longer exists.", "Project no longer exists."):
            for headers in ({"X-TTM-Kanban-Drag": "true"}, {"HX-Request": "true"}):
                with self.subTest(error_msg=error_msg, headers=headers), patch(
                    "tasks.views.change_task_status", side_effect=DomainError(error_msg)
                ):
                    response = self.client.post(
                        self.status_url, {"status": "done", "task_id": self.task.pk},
                        headers=headers,
                    )
                    self.assertEqual(response.status_code, 409)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "todo")
        self.assertEqual(ActivityLog.objects.count(), log_count)

    def test_deleted_card_url_cannot_act_on_recreated_same_title(self):
        self.client.force_login(self.owner)
        old_id = self.task.pk
        old_slug = self.task.slug
        delete_task(task=self.task, actor=self.owner)
        replacement = create_task(
            project=self.project, title="Existing task", description="", priority="medium",
            due_date=None, assignee=None, created_by=self.owner,
        )
        self.assertNotEqual(replacement.slug, old_slug)
        self.assertEqual(self.client.get(self.detail_url).status_code, 404)
        self.assertEqual(self.client.post(
            self.status_url, {"status": "done", "task_id": old_id},
            headers={"X-TTM-Kanban-Drag": "true"},
        ).status_code, 404)
        self.assertEqual(self.client.post(self.status_url, {"status": "done"}).status_code, 404)
        replacement.refresh_from_db()
        self.assertEqual(replacement.status, "todo")

    def test_unknown_status_filter_consistently_shows_board_and_list(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.list_url, {"status": "unknown"})
        self.assertContains(response, f'id="kanban-card-{self.task.id}"', count=1)
        self.assertContains(response, f'id="task-card-{self.task.id}"', count=1)
        self.assertContains(response, 'name="filter_status" value=""')
        filtered = self.client.get(self.list_url, {"status": "done"})
        self.assertNotContains(filtered, f'id="kanban-card-{self.task.id}"')
        self.assertNotContains(filtered, f'id="task-card-{self.task.id}"')

    def test_filters_keep_clear_control_and_only_listen_to_local_selects(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.list_url)
        self.assertContains(response, 'class="btn btn-sm btn-outline-secondary btn-clear-filters"')
        self.assertContains(response, "change target:select")
        self.assertNotContains(response, "change from:select")
        filtered = self.client.get(
            self.list_url, {"status": "done"}, headers={"HX-Request": "true"}
        )
        self.assertContains(filtered, 'name="filter_status" value="done"')
        cleared = self.client.get(self.list_url, {"clear": "1"}, headers={"HX-Request": "true"})
        self.assertContains(cleared, 'id="task-filter-wrapper" hx-swap-oob="innerHTML"')
        self.assertContains(cleared, "No tasks in Done.")


class KanbanJavascriptRegressionTests(SimpleTestCase):
    def test_kanban_client_event_contract(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node is required for executable JavaScript event regression tests")
        completed = subprocess.run(
            [node, "--test", str(settings.BASE_DIR / "tasks/tests_js/kanban.test.cjs")],
            cwd=settings.BASE_DIR,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
