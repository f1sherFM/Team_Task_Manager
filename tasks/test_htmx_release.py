"""Task-list, Kanban and HTMX navigation regressions."""

import shutil
import subprocess
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from activity.models import ActivityLog
from core.exceptions import DomainError
from projects.services import create_project
from tasks.models import Task, TaskStatus
from tasks.services import archive_task, create_task, delete_task
from workspaces.models import Membership, MembershipRole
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

    def test_draft_scope_uses_immutable_project_id_on_full_and_partial_pages(self):
        self.client.force_login(self.owner)
        old_id = self.project.pk
        for headers in ({}, {"HX-Request": "true", "HX-Target": "tasks-view-container"}):
            with self.subTest(headers=headers):
                response = self.client.get(self.list_url, headers=headers)
                self.assertContains(response, f'data-user-id="{self.owner.pk}"', count=1)
                self.assertContains(response, f'data-project-id="{old_id}"', count=1)

        # A project route can be reused after deleting its previous record.
        original_name = self.project.name
        original_slug = self.project.slug
        self.project.delete()
        replacement = create_project(
            workspace=self.workspace, name=original_name, description="", created_by=self.owner
        )
        self.assertEqual(replacement.slug, original_slug)
        self.assertNotEqual(replacement.pk, old_id)
        response = self.client.get(self.list_url)
        self.assertContains(response, f'data-project-id="{replacement.pk}"', count=1)
        self.assertNotContains(response, f'data-project-id="{old_id}"')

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


class FilterConsistencyRegressionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="filter_owner")
        cls.workspace = create_workspace(owner=cls.owner, name="Filter Workspace")
        cls.project = create_project(
            workspace=cls.workspace, name="Filter Project", description="", created_by=cls.owner
        )
        cls.project_kwargs = {
            "workspace_slug": cls.workspace.slug,
            "project_slug": cls.project.slug,
        }
        cls.list_url = reverse("project-task-list", kwargs=cls.project_kwargs)
        cls.quick_url = reverse("kanban-task-quick-create", kwargs=cls.project_kwargs)
        cls.more_url = reverse("kanban-column-load-more", kwargs=cls.project_kwargs)
        cls.done_high = cls.new_task("Matching", status="done", priority="high")
        cls.done_low = cls.new_task("Other priority", status="done", priority="low")
        cls.todo_high = cls.new_task("Other status", priority="high")

    @classmethod
    def new_task(cls, title, *, status="todo", priority="medium", assignee=None, due_date=None):
        return create_task(
            project=cls.project, title=title, description="", priority=priority,
            due_date=due_date, assignee=assignee, status=status, created_by=cls.owner,
        )

    def setUp(self):
        self.client.force_login(self.owner)

    def test_bad_assignee_does_not_discard_other_list_and_board_filters(self):
        for invalid in ("bad", "-1", "0", "99999999999999999999999999999999"):
            with self.subTest(assignee=invalid):
                response = self.client.get(self.list_url, {
                    "status": "done", "priority": "high", "assignee": invalid,
                })
                self.assertEqual(list(response.context["tasks"]), [self.done_high])
                board = response.context["kanban_board"]
                self.assertEqual(board["done"]["tasks"], [self.done_high])
                self.assertEqual(board["todo"]["tasks"], [])
                self.assertEqual(response.context["current_filters"]["assignee"], "")
                self.assertContains(response, 'name="filter_priority" value="high"')

    def test_aliases_canonicalized_in_form_hidden_fields_and_pagination(self):
        assigned = self.new_task("Assigned archive", assignee=self.owner)
        archive_task(task=assigned, actor=self.owner)
        archive_task(task=self.todo_high, actor=self.owner)
        for index in range(20):
            archive_task(task=self.new_task(f"Archived {index}"), actor=self.owner)

        response = self.client.get(self.list_url, {"is_archived": "true", "assignee": "none"})
        self.assertEqual(response.context["current_filters"]["assignee"], "unassigned")
        self.assertEqual(response.context["current_filters"]["is_archived"], "1")
        self.assertEqual(response.context["page_obj"].paginator.count, 21)
        self.assertContains(response, '<option value="unassigned" selected>')
        self.assertContains(response, '<option value="1" selected>')
        self.assertContains(response, 'name="filter_assignee" value="unassigned"')
        self.assertContains(response, 'name="filter_is_archived" value="1"')
        self.assertContains(response, 'href="?assignee=unassigned&amp;is_archived=1&amp;page=2"')
        self.assertContains(response, 'hx-get="?page=2" hx-include="#task-filter-form"')
        self.assertContains(response, 'hx-sync="#task-filter-form:replace"')
        next_page = self.client.get(self.list_url, {
            "page": 2, "assignee": "unassigned", "is_archived": "1",
        })
        self.assertEqual(len(next_page.context["tasks"]), 1)

    def test_quick_add_invalid_filters_keep_priority_search_and_status(self):
        headers = {"HX-Request": "true"}
        data = {
            "status": "todo", "priority": "medium", "title": "Low match",
            "filter_status": "todo", "filter_priority": "high",
            "filter_search": "Match", "filter_assignee": "invalid",
            "filter_is_overdue": "invalid",
        }
        # The task really exists but should not appear under the high-priority filter.
        response = self.client.post(self.quick_url, data, headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")
        self.assertEqual(response.headers["X-TTM-Task-Created"], "true")
        self.assertTrue(Task.objects.filter(title="Low match").exists())

        response = self.client.post(self.quick_url, {
            **data, "title": "Match High", "priority": "high",
        }, headers=headers)
        self.assertContains(response, "Match High")
        self.assertEqual(response.headers["X-TTM-Task-Created"], "true")

    def test_load_more_invalid_assignee_and_overdue_keep_other_filters(self):
        response = self.client.get(self.more_url, {
            "status": "done", "priority": "high", "search": "Matching",
            "assignee": "bad", "is_overdue": "bad",
        })
        self.assertContains(response, f'id="kanban-card-{self.done_high.id}"')
        self.assertNotContains(response, f'id="kanban-card-{self.done_low.id}"')
        self.assertNotContains(response, f'id="kanban-card-{self.todo_high.id}"')

    def test_drag_response_reports_current_overdue_state_in_both_directions(self):
        task = self.new_task("Overdue", due_date=timezone.localdate() - timedelta(days=1))
        url = reverse("task-status-update", kwargs={
            **self.project_kwargs, "task_slug": task.slug,
        })
        self.assertContains(self.client.get(self.list_url), 'title="Due date (Overdue!)"')
        for status, expected in (("done", False), ("todo", True)):
            response = self.client.post(url, {
                "task_id": task.pk, "status": status,
            }, headers={"X-TTM-Kanban-Drag": "true"})
            self.assertEqual(response.status_code, 200)
            self.assertIs(response.json()["is_overdue"], expected)
            self.assertEqual(response.json()["status"], status)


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
