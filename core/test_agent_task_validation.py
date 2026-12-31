from io import StringIO

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from mcp.server.fastmcp.exceptions import ToolError

from activity.models import ActivityLog
from core.agent import stable_ref
from core.mcp_server import server
from projects.services import create_project
from tasks.models import Task, TaskPriority, TaskUrlReservation
from workspaces.services import create_workspace


class AgentTaskValidationTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("owner")
        self.ws = create_workspace(owner=self.owner, name="Office")
        self.project = create_project(
            workspace=self.ws, name="Plan", description="", created_by=self.owner
        )
        self.refs = dict(
            actor="owner", workspace=stable_ref(self.ws), project=stable_ref(self.project)
        )
        self.mcp_refs = {f"{key}_ref": val for key, val in self.refs.items()}
        call_command("agent_create_task", **self.refs, title="Original", stdout=StringIO())
        self.task = Task.objects.get()

    def invoke(self, channel, action, **fields):
        if channel == "mcp":
            refs = self.mcp_refs.copy()
            if action == "update":
                refs["task_ref"] = stable_ref(self.task)
            return async_to_sync(server.call_tool)(f"ttm_{action}_task", {**refs, **fields})
        refs = self.refs.copy()
        if action == "update":
            refs["task"] = stable_ref(self.task)
        return call_command(f"agent_{action}_task", **refs, **fields, stdout=StringIO())

    def test_both_entry_points_reject_invalid_fields_atomically(self):
        events = ActivityLog.objects.count()
        for channel in ["cli", "mcp"]:
            for action in ["create", "update"]:
                for fields, field in [
                    ({"title": ""}, "title"),
                    ({"title": "   "}, "title"),
                    ({"title": "x" * 256}, "title"),
                    ({"title": "Otherwise valid", "priority": "hig"}, "priority"),
                    ({"title": "Otherwise valid", "priority": ""}, "priority"),
                ]:
                    with self.subTest(channel=channel, action=action, field=fields):
                        with self.assertRaisesRegex(
                            ToolError if channel == "mcp" else CommandError, field
                        ):
                            self.invoke(channel, action, **fields, description="Not saved")
                        self.task.refresh_from_db()
                        self.assertEqual(
                            (self.task.title, self.task.priority, self.task.description),
                            ("Original", TaskPriority.MEDIUM, ""),
                        )
                        self.assertEqual(Task.objects.count(), 1)
                        self.assertEqual(TaskUrlReservation.objects.count(), 1)
                        self.assertEqual(ActivityLog.objects.count(), events)

    def test_each_valid_priority_round_trips_on_both_entry_points(self):
        for channel in ["cli", "mcp"]:
            for priority in TaskPriority.values:
                with self.subTest(channel=channel, priority=priority):
                    title = f"{channel} {priority}"
                    self.invoke(channel, "create", title=title, priority=priority)
                    self.assertEqual(Task.objects.get(title=title).priority, priority)
                    self.invoke(channel, "update", priority=priority)
                    self.task.refresh_from_db()
                    self.assertEqual(self.task.priority, priority)
