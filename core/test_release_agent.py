"""Agent request regressions at the ordinary management-command entry point."""

import json
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from activity.models import ActivityLog
from core.agent import create_task_for_agent, resolve_task, stable_ref, update_task_for_agent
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
            workspace=stable_ref(self.workspace),
            project=stable_ref(self.project),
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
            workspace_ref=stable_ref(self.workspace),
            project_ref=stable_ref(self.project),
            title=title,
        )

    def test_retired_slug_cannot_fall_back_to_replacement_task_title(self):
        original = self._agent_task("alpha")
        retired = original.slug
        retired_ref = stable_ref(original)
        delete_task(task=original, actor=self.owner)
        replacement = self._agent_task("alpha")
        self.assertNotEqual(replacement.slug, retired)
        with self.assertRaisesMessage(DomainError, "was not found or is no longer accessible"):
            update_task_for_agent(
                actor_ref=self.owner.username,
                workspace_ref=stable_ref(self.workspace),
                project_ref=stable_ref(self.project),
                task_ref=retired_ref,
                status=TaskStatus.DONE,
            )
        replacement.refresh_from_db()
        self.assertEqual(replacement.status, TaskStatus.TODO)
        updated = update_task_for_agent(
            actor_ref=self.owner.username,
            workspace_ref=stable_ref(self.workspace),
            project_ref=stable_ref(self.project),
            task_ref=stable_ref(replacement),
            status=TaskStatus.DONE,
        )
        self.assertEqual(updated.pk, replacement.pk)
        self.assertEqual(updated.status, TaskStatus.DONE)
        # Human-readable title discovery remains read-only.
        title_task = self._agent_task("Human readable task")
        self.assertEqual(
            resolve_task(project=self.project, task_ref="Human readable task"), title_task
        )

    def test_explicit_read_title_distinguishes_retired_slug_and_still_requires_write_id(self):
        from asgiref.sync import async_to_sync

        from core.mcp_server import ttm_apply_request

        original = self._agent_task("alpha")
        retired_slug = original.slug
        delete_task(task=original, actor=self.owner)
        replacement = self._agent_task("alpha")
        with self.assertRaisesMessage(DomainError, "has been retired"):
            resolve_task(project=self.project, task_ref=retired_slug)
        with self.assertRaisesMessage(DomainError, "has been retired"):
            resolve_task(project=self.project, task_ref=f"slug:{retired_slug}")
        self.assertEqual(
            resolve_task(project=self.project, task_ref=f"slug:{replacement.slug}"),
            replacement,
        )

        request_text = (
            "action: update_task\n"
            f"workspace: {stable_ref(self.workspace)}\n"
            f"project: {stable_ref(self.project)}\n"
            "task: title:alpha\nstatus: done"
        )
        stdout = StringIO()
        call_command(
            "agent_capture_request",
            actor=self.owner.username,
            request=request_text,
            preview=True,
            stdout=stdout,
        )
        self.assertEqual(json.loads(stdout.getvalue())[0]["task_ref"], stable_ref(replacement))
        mcp_preview = async_to_sync(ttm_apply_request)(
            actor_ref=self.owner.username, request_text=request_text, preview=True
        )
        self.assertEqual(mcp_preview[0]["task_ref"], stable_ref(replacement))
        with self.assertRaisesMessage(CommandError, "require an exact id:<pk>"):
            call_command(
                "agent_capture_request",
                actor=self.owner.username,
                request=request_text,
                stdout=StringIO(),
            )
        with self.assertRaisesMessage(ValueError, "require an exact id:<pk>"):
            async_to_sync(ttm_apply_request)(
                actor_ref=self.owner.username, request_text=request_text
            )
        replacement.refresh_from_db()
        self.assertEqual(replacement.status, TaskStatus.TODO)

        # Even a live slug collision can be disambiguated on read without
        # silently preferring that route over the explicitly requested title.
        live_slug_task = self._agent_task("Release Notes")
        live_title_task = self._agent_task(live_slug_task.slug)
        self.assertEqual(
            resolve_task(project=self.project, task_ref=f"slug:{live_slug_task.slug}"),
            live_slug_task,
        )
        self.assertEqual(
            resolve_task(project=self.project, task_ref=f"title:{live_slug_task.slug}"),
            live_title_task,
        )

        # A later duplicate cannot be picked by the explicit title either.
        self._agent_task("ALPHA")
        with self.assertRaisesMessage(DomainError, "is ambiguous"):
            resolve_task(project=self.project, task_ref="title:alpha")

    def test_title_and_slug_writes_fail_closed_even_when_successor_matches(self):
        original = self._agent_task("Release notes")
        old_title, old_slug = original.title, original.slug
        delete_task(task=original, actor=self.owner)
        successor = self._agent_task(old_title)
        for reference in (old_title, old_slug, successor.title, successor.slug):
            with self.subTest(reference=reference):
                with self.assertRaisesMessage(DomainError, "require an exact id:<pk>"):
                    update_task_for_agent(
                        actor_ref=self.owner.username,
                        workspace_ref=stable_ref(self.workspace),
                        project_ref=stable_ref(self.project),
                        task_ref=reference,
                        status=TaskStatus.DONE,
                    )
        successor.refresh_from_db()
        self.assertEqual(successor.status, TaskStatus.TODO)

    def test_stale_project_reference_never_selects_another_project(self):
        original = self._agent_task("Same task")
        old_project_ref, old_project_slug = stable_ref(self.project), self.project.slug
        old_task_ref = stable_ref(original)
        self.project.delete()
        contender = create_project(
            workspace=self.workspace,
            name="Contender",
            description="",
            created_by=self.owner,
        )
        # A live project now has a name equal to the deleted project's slug.
        contender.name = old_project_slug
        contender.save(update_fields=["name"])
        contender_task = create_task_for_agent(
            actor_ref=self.owner.username,
            workspace_ref=stable_ref(self.workspace),
            project_ref=stable_ref(contender),
            title="Same task",
        )
        reincarnated = create_project(
            workspace=self.workspace,
            name="Agent release project",
            description="",
            created_by=self.owner,
        )
        self.assertEqual(reincarnated.slug, old_project_slug)
        for reference in (old_project_ref, old_project_slug):
            with self.subTest(reference=reference):
                with self.assertRaises(DomainError):
                    create_task_for_agent(
                        actor_ref=self.owner.username,
                        workspace_ref=stable_ref(self.workspace),
                        project_ref=reference,
                        title="Must not be created",
                    )
                with self.assertRaises(DomainError):
                    update_task_for_agent(
                        actor_ref=self.owner.username,
                        workspace_ref=stable_ref(self.workspace),
                        project_ref=reference,
                        task_ref=old_task_ref,
                        status=TaskStatus.DONE,
                    )
        with self.assertRaises(DomainError):
            update_task_for_agent(
                actor_ref=self.owner.username,
                workspace_ref=stable_ref(self.workspace),
                project_ref=stable_ref(reincarnated),
                task_ref=old_task_ref,
                status=TaskStatus.DONE,
            )
        contender_task.refresh_from_db()
        self.assertEqual(contender_task.status, TaskStatus.TODO)
        self.assertFalse(Task.objects.filter(title="Must not be created").exists())

    def test_stale_workspace_ref_rejects_recreated_workspace(self):
        from core.agent import create_project_for_agent

        workspace_ref, workspace_slug = stable_ref(self.workspace), self.workspace.slug
        name = self.workspace.name
        self.workspace.delete()
        replacement = create_workspace(owner=self.owner, name=name)
        self.assertEqual(replacement.slug, workspace_slug)
        for reference in (workspace_ref, workspace_slug):
            with self.subTest(reference=reference):
                with self.assertRaises(DomainError):
                    create_project_for_agent(
                        actor_ref=self.owner.username,
                        workspace_ref=reference,
                        name="Never created",
                    )
        self.assertFalse(replacement.projects.exists())

    def test_mutation_id_chain_cannot_escape_membership_or_project(self):
        task = self._agent_task("Protected target")
        other_workspace = create_workspace(owner=self.owner, name="Other workspace")
        other_project = create_project(
            workspace=other_workspace, name="Other project", description="", created_by=self.owner,
        )
        for workspace, project in (
            (other_workspace, self.project),
            (other_workspace, other_project),
            (self.workspace, other_project),
        ):
            with self.subTest(workspace=workspace.pk, project=project.pk):
                with self.assertRaises(DomainError):
                    update_task_for_agent(
                        actor_ref=self.owner.username,
                        workspace_ref=stable_ref(workspace),
                        project_ref=stable_ref(project),
                        task_ref=stable_ref(task),
                        status=TaskStatus.DONE,
                    )
        with self.assertRaises(DomainError):
            update_task_for_agent(
                actor_ref=self.member.username,
                workspace_ref=stable_ref(other_workspace),
                project_ref=stable_ref(other_project),
                task_ref=stable_ref(task),
                status=TaskStatus.DONE,
            )
        task.refresh_from_db()
        self.assertEqual(task.status, TaskStatus.TODO)

    def test_agent_batch_new_project_alias_uses_created_row_not_name(self):
        from core.agent import execute_agent_batch_request

        workspace_ref = stable_ref(self.workspace)
        name = self.project.name
        result = execute_agent_batch_request(
            actor_ref=self.owner.username,
            request_text=(
                f"action: create_project\nworkspace: {workspace_ref}\nname: {name}\n"
                "---\n"
                f"action: create_task\nworkspace: {workspace_ref}\nproject: new:1\n"
                "title: Aliased task\n"
            ),
        )
        self.assertNotEqual(result[0]["project_ref"], stable_ref(self.project))
        self.assertEqual(result[0]["project_ref"], result[1]["project_ref"])
        self.assertFalse(self.project.tasks.filter(title="Aliased task").exists())
        task = Task.objects.get(title="Aliased task")
        self.assertEqual(stable_ref(task), result[1]["task_ref"])

    def test_markdown_update_bullet_is_label_until_explicit_title(self):
        from core.agent import execute_agent_batch_request

        task = self._agent_task("Original title")
        request = (
            f"Workspace: {stable_ref(self.workspace)}\n"
            f"Project: {stable_ref(self.project)}\n"
            "Task Action: update_task\n"
            "- [x] Stale checklist label\n"
            f"  task: {stable_ref(task)}\n"
            '  description: Mention title "Not a rename" in notes\n'
        )
        preview = execute_agent_batch_request(
            actor_ref=self.owner.username, request_text=request, preview=True
        )
        self.assertIsNone(preview[0]["title"])
        result = execute_agent_batch_request(
            actor_ref=self.owner.username, request_text=request
        )
        task.refresh_from_db()
        self.assertEqual(task.title, "Original title")
        self.assertEqual(result[0]["title"], "Original title")
        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(task.description, 'Mention title "Not a rename" in notes')

        explicit = request + "  title: Explicit new title\n"
        preview = execute_agent_batch_request(
            actor_ref=self.owner.username, request_text=explicit, preview=True
        )
        self.assertEqual(preview[0]["title"], "Explicit new title")
        execute_agent_batch_request(actor_ref=self.owner.username, request_text=explicit)
        task.refresh_from_db()
        self.assertEqual(task.title, "Explicit new title")

    def test_new_project_alias_accepts_equivalent_quoted_workspace_ref(self):
        from core.agent import execute_agent_batch_request

        workspace_ref = stable_ref(self.workspace)
        request = (
            f"action: create_project\nworkspace: {workspace_ref}\nname: New project\n"
            "---\n"
            f'action: create_task\nworkspace: " {workspace_ref} "\nproject: new:1\n'
            "title: Canonical workspace\n"
        )
        preview = execute_agent_batch_request(
            actor_ref=self.owner.username, request_text=request, preview=True
        )
        self.assertEqual(preview[1]["workspace_ref"], workspace_ref)
        self.assertEqual(preview[1]["project_ref"], "new:1")
        result = execute_agent_batch_request(
            actor_ref=self.owner.username, request_text=request
        )
        self.assertEqual(result[0]["workspace_ref"], result[1]["workspace_ref"])
        self.assertEqual(result[0]["project_ref"], result[1]["project_ref"])
        self.assertTrue(Task.objects.filter(title="Canonical workspace").exists())

    def test_new_project_alias_rejects_other_workspace_and_rolls_back(self):
        from core.agent import execute_agent_batch_request

        other = create_workspace(owner=self.owner, name="Other agent workspace")
        for invalid_ref in (stable_ref(other), self.workspace.name, ""):
            with self.subTest(reference=invalid_ref):
                with self.assertRaises(DomainError):
                    execute_agent_batch_request(
                        actor_ref=self.owner.username,
                        request_text=(
                            "action: create_project\n"
                            f"workspace: {stable_ref(self.workspace)}\nname: Rolled back\n"
                            "---\n"
                            f'action: create_task\nworkspace: " {invalid_ref} "\n'
                            "project: new:1\ntitle: Never created\n"
                        ),
                    )
                self.assertFalse(self.workspace.projects.filter(name="Rolled back").exists())
                self.assertFalse(Task.objects.filter(title="Never created").exists())

    def test_agent_listing_does_not_fetch_unused_tags_or_checklists(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from core.agent import list_tasks_for_agent
        from tasks.services import add_checklist_item, assign_tag_to_task, create_task_tag

        task = self._agent_task("Minimal listing")
        tag = create_task_tag(workspace=self.workspace, name="Unused tag", actor=self.owner)
        assign_tag_to_task(task=task, tag=tag, actor=self.owner)
        add_checklist_item(task=task, text="Unused checklist item", actor=self.owner)
        with CaptureQueriesContext(connection) as queries:
            listing = list_tasks_for_agent(
                actor_ref=self.owner.username,
                workspace_ref=stable_ref(self.workspace),
                project_ref=stable_ref(self.project),
            )
        self.assertEqual(listing[0]["ref"], stable_ref(task))
        self.assertEqual(listing[0]["title"], task.title)
        for query in queries:
            self.assertNotIn('"tasks_taskchecklistitem"', query["sql"])
            self.assertNotIn('"tasks_task_tags"', query["sql"])

    def test_batch_and_markdown_reject_unbound_mutation_and_roll_back(self):
        from core.agent import execute_agent_batch_request

        workspace_ref, project_ref = stable_ref(self.workspace), stable_ref(self.project)
        task = self._agent_task("Existing task")
        before = ActivityLog.objects.filter(workspace=self.workspace).count()
        with self.assertRaisesMessage(DomainError, "require an exact id:<pk>"):
            execute_agent_batch_request(
                actor_ref=self.owner.username,
                request_text=(
                    f"action: create_task\nworkspace: {workspace_ref}\nproject: {project_ref}\n"
                    "title: Roll back me\n---\n"
                    f"action: update_task\nworkspace: {workspace_ref}\nproject: {project_ref}\n"
                    f"task: {task.title}\nstatus: done\n"
                ),
            )
        self.assertFalse(Task.objects.filter(title="Roll back me").exists())
        with self.assertRaisesMessage(DomainError, "require an explicit task reference"):
            execute_agent_batch_request(
                actor_ref=self.owner.username,
                request_text=(
                    f"Workspace: {workspace_ref}\nProject: {project_ref}\n"
                    f"Task Action: update_task\n- [x] {task.title}\n"
                ),
            )
        task.refresh_from_db()
        self.assertEqual(task.status, TaskStatus.TODO)
        self.assertEqual(ActivityLog.objects.filter(workspace=self.workspace).count(), before)

    def test_stable_assignee_ref_does_not_follow_reused_username(self):
        username, assignee_ref = self.member.username, stable_ref(self.member)
        self.member.delete()
        replacement = User.objects.create_user(username=username)
        Membership.objects.create(
            workspace=self.workspace, user=replacement, role=MembershipRole.MEMBER
        )
        for reference in (username, assignee_ref):
            with self.subTest(reference=reference):
                with self.assertRaises(DomainError):
                    create_task_for_agent(
                        actor_ref=self.owner.username,
                        workspace_ref=stable_ref(self.workspace),
                        project_ref=stable_ref(self.project),
                        title="Assignment must fail",
                        assignee_ref=reference,
                    )
        self.assertFalse(Task.objects.filter(title="Assignment must fail").exists())

    def test_read_preview_and_mcp_return_stable_refs_without_title_writes(self):
        from asgiref.sync import async_to_sync

        from core.agent import list_tasks_for_agent, preview_agent_request
        from core.mcp_server import ttm_update_task

        task = create_task_for_agent(
            actor_ref=self.owner.username,
            workspace_ref=stable_ref(self.workspace),
            project_ref=stable_ref(self.project),
            title="Discover me",
            assignee_ref=stable_ref(self.member),
        )
        payload = preview_agent_request(
            actor_ref=self.owner.username,
            request_text=(
                "action: update_task\n"
                f"workspace: {self.workspace.name}\nproject: {self.project.name}\n"
                f"task: {task.title}\nstatus: done\n"
            ),
        )
        listing = list_tasks_for_agent(
            actor_ref=self.owner.username,
            workspace_ref=self.workspace.name,
            project_ref=self.project.name,
        )
        self.assertEqual(payload["task_ref"], listing[0]["ref"])
        with self.assertRaisesMessage(ValueError, "require an exact id:<pk>"):
            async_to_sync(ttm_update_task)(
                actor_ref=self.owner.username,
                workspace_ref=payload["workspace_ref"],
                project_ref=payload["project_ref"],
                task_ref=task.title,
                status=TaskStatus.DONE,
            )
        response = async_to_sync(ttm_update_task)(
            actor_ref=self.owner.username,
            workspace_ref=payload["workspace_ref"],
            project_ref=payload["project_ref"],
            task_ref=payload["task_ref"],
            status=TaskStatus.DONE,
        )
        self.assertEqual(response["task_ref"], payload["task_ref"])
        self.assertEqual(response["status"], TaskStatus.DONE)
        self.assertEqual(response["assignee"], self.member.username)
        self.assertEqual(response["assignee_ref"], stable_ref(self.member))
