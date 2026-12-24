from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from projects.services import create_project
from tasks.models import Task
from tasks.services import archive_task, create_task
from workspaces.services import create_workspace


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
