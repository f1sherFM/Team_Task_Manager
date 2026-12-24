"""Agent request regressions at the ordinary management-command entry point."""

import json
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from activity.models import ActivityLog
from core.agent import create_task_for_agent, resolve_task, update_task_for_agent
from core.exceptions import DomainError
from projects.services import create_project
from tasks.models import Task, TaskStatus
from tasks.services import delete_task
from workspaces.models import Membership, MembershipRole
from workspaces.services import create_workspace

User = get_user_model()


class AgentCreateReleaseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="release_agent_owner")
        cls.member = User.objects.create_user(username="release_agent_member")
        cls.workspace = create_workspace(owner=cls.owner, name="Agent release workspace")
        Membership.objects.create(
            workspace=cls.workspace, user=cls.member, role=MembershipRole.MEMBER
        )
        cls.project = create_project(
            workspace=cls.workspace,
            name="Agent release project",
            description="",
            created_by=cls.owner,
        )

    def _command(self, *, actor, title, status):
        stdout = StringIO()
        call_command(
            "agent_create_task",
            actor=actor.username,
            workspace=self.workspace.slug,
            project=self.project.slug,
            title=title,
            status=status,
            stdout=stdout,
        )
        return json.loads(stdout.getvalue())

    def test_invalid_initial_status_has_no_task_or_audit(self):
        before = ActivityLog.objects.filter(workspace=self.workspace).count()
        with self.assertRaisesMessage(CommandError, "Invalid task status"):
            self._command(actor=self.owner, title="Invalid", status="not-a-status")
        self.assertFalse(Task.objects.filter(project=self.project, title="Invalid"))
        self.assertEqual(ActivityLog.objects.filter(workspace=self.workspace).count(), before)

    def test_member_denied_initial_status_has_no_task_or_audit(self):
        before = ActivityLog.objects.filter(workspace=self.workspace).count()
        with self.assertRaisesMessage(CommandError, "Status change requires admin access"):
            self._command(actor=self.member, title="Denied", status=TaskStatus.DONE)
        self.assertFalse(Task.objects.filter(project=self.project, title="Denied"))
        self.assertEqual(ActivityLog.objects.filter(workspace=self.workspace).count(), before)

    def test_successful_initial_status_is_returned_persisted_and_audited(self):
        payload = self._command(
            actor=self.owner, title="Initial progress", status=TaskStatus.IN_PROGRESS
        )
        task = Task.objects.get(project=self.project, slug=payload["task"])
        self.assertEqual(payload["status"], TaskStatus.IN_PROGRESS)
        self.assertEqual(task.status, TaskStatus.IN_PROGRESS)
        logs = list(
            ActivityLog.objects.filter(
                workspace=self.workspace, target_type="task", target_id=str(task.pk)
            ).order_by("id")
        )
        self.assertEqual([log.action for log in logs], ["task_created", "task_status_changed"])
        self.assertEqual(
            logs[1].metadata, {"previous_status": TaskStatus.TODO, "status": task.status}
        )

    def _agent_task(self, title):
        return create_task_for_agent(
            actor_ref=self.owner.username,
            workspace_ref=self.workspace.slug,
            project_ref=self.project.slug,
            title=title,
        )

    def test_retired_slug_cannot_fall_back_to_replacement_task_title(self):
        original = self._agent_task("alpha")
        retired = original.slug
        delete_task(task=original, actor=self.owner)
        replacement = self._agent_task("alpha")
        self.assertNotEqual(replacement.slug, retired)
        with self.assertRaisesMessage(DomainError, "has been retired"):
            update_task_for_agent(
                actor_ref=self.owner.username,
                workspace_ref=self.workspace.slug,
                project_ref=self.project.slug,
                task_ref=retired,
                status=TaskStatus.DONE,
            )
        replacement.refresh_from_db()
        self.assertEqual(replacement.status, TaskStatus.TODO)
        updated = update_task_for_agent(
            actor_ref=self.owner.username,
            workspace_ref=self.workspace.slug,
            project_ref=self.project.slug,
            task_ref=replacement.slug,
            status=TaskStatus.DONE,
        )
        self.assertEqual(updated.pk, replacement.pk)
        self.assertEqual(updated.status, TaskStatus.DONE)
        # Unissued human-readable titles remain supported by the CLI.
        title_task = self._agent_task("Human readable task")
        self.assertEqual(
            resolve_task(project=self.project, task_ref="Human readable task"), title_task
        )
