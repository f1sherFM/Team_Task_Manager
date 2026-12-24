"""Release gates for admin action permissions and catalog/cascade races."""

import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue

from django.contrib import admin
from django.contrib.auth.models import Permission
from django.db import connection, connections, transaction
from django.test import RequestFactory, TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from activity.models import ActivityLog
from comments.models import Comment
from comments.services import add_comment, soft_delete_comment
from core.exceptions import DomainError
from projects.models import Project
from projects.services import archive_project, unarchive_project
from tasks.models import Task, TaskTag
from tasks.services import (
    archive_task,
    assign_tag_to_task,
    delete_task_tag,
    remove_tag_from_task,
    restore_task,
)
from tasks.test_round4_backend import BackendFixture
from workspaces.models import Workspace
from workspaces.services import delete_workspace


class AdminAndCatalogTests(BackendFixture, TestCase):
    def test_staff_archive_actions_require_change_permission_on_get_and_post(self):
        staff = self.creator
        staff.is_staff = True
        staff.save(update_fields=["is_staff"])
        staff.user_permissions.add(Permission.objects.get(codename="view_task"))
        self.client.force_login(staff)
        url = reverse("admin:tasks_task_changelist")
        for action, initial in (
            ("archive_selected_tasks", False), ("restore_selected_tasks", True)
        ):
            with self.subTest(action=action):
                if initial:
                    archive_task(task=self.task, actor=staff)
                original = ActivityLog.objects.count()
                listing = self.client.get(url)
                self.assertEqual(listing.status_code, 200)
                self.assertNotContains(listing, f'value="{action}"')
                result = self.client.post(url, {
                    "action": action, "_selected_action": [self.task.pk], "index": "0",
                })
                self.assertIn(result.status_code, (200, 302, 403))
                self.task.refresh_from_db()
                self.assertEqual(self.task.is_archived, initial)
                self.assertEqual(ActivityLog.objects.count(), original)
        staff.user_permissions.add(Permission.objects.get(codename="change_task"))
        # Authentication reloads the permissions on the next HTTP request.
        for action, expected in (
            ("restore_selected_tasks", False), ("archive_selected_tasks", True)
        ):
            listing = self.client.get(url)
            self.assertContains(listing, f'value="{action}"')
            result = self.client.post(url, {
                "action": action, "_selected_action": [self.task.pk], "index": "0",
            })
            self.assertEqual(result.status_code, 302)
            self.task.refresh_from_db()
            self.assertEqual(self.task.is_archived, expected)

    def test_change_permission_does_not_replace_domain_authority(self):
        staff = self.other  # Member but neither creator nor assignee.
        staff.is_staff = True
        staff.save(update_fields=["is_staff"])
        staff.user_permissions.add(Permission.objects.get(codename="change_task"))
        self.client.force_login(staff)
        original = ActivityLog.objects.count()
        self.client.post(reverse("admin:tasks_task_changelist"), {
            "action": "archive_selected_tasks", "_selected_action": [self.task.pk], "index": "0",
        })
        self.task.refresh_from_db()
        self.assertFalse(self.task.is_archived)
        self.assertEqual(ActivityLog.objects.count(), original)

    def test_tag_delete_requires_explicit_detach_and_cannot_mutate_archive(self):
        assign_tag_to_task(task=self.task, tag=self.tag, actor=self.creator)
        client = APIClient()
        client.force_authenticate(self.owner)
        url = f"/api/workspaces/{self.workspace.slug}/tags/{self.tag.pk}/"
        for state in ("active", "archived-task", "archived-project"):
            with self.subTest(state=state):
                if state == "archived-task":
                    archive_task(task=self.task, actor=self.creator)
                elif state == "archived-project":
                    restore_task(task=self.task, actor=self.creator)
                    archive_project(project=self.project, actor=self.owner)
                before = ActivityLog.objects.count()
                response = client.delete(url)
                self.assertEqual(response.status_code, 400)
                self.assertIn("Detach it first", str(response.data))
                self.assertTrue(self.task.tags.filter(pk=self.tag.pk).exists())
                self.assertEqual(ActivityLog.objects.count(), before)
        unarchive_project(project=self.project, actor=self.owner)
        remove_tag_from_task(task=self.task, tag=self.tag, actor=self.creator)
        self.assertEqual(client.delete(url).status_code, 204)
        self.assertFalse(TaskTag.objects.filter(pk=self.tag.pk).exists())

    def test_admin_delete_has_same_attached_tag_guard(self):
        assign_tag_to_task(task=self.task, tag=self.tag, actor=self.creator)
        self.owner.is_staff = True
        self.owner.save(update_fields=["is_staff"])
        self.owner.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="tasks", content_type__model="tasktag"
        ))
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("admin:tasks_tasktag_delete", args=[self.tag.pk]), {"post": "yes"}, follow=True
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Detach it first")
        self.assertTrue(self.task.tags.filter(pk=self.tag.pk).exists())


class ConcurrentBackendTests(BackendFixture, TransactionTestCase):
    def setUp(self):
        if connection.vendor != "postgresql":
            self.skipTest("Concurrency regression requires PostgreSQL row locks.")
        super().setUp()

    def launch(self, pool, pids, operation):
        def worker():
            try:
                with connections["default"].cursor() as cursor:
                    cursor.execute("SET statement_timeout = '15s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    pids.put(cursor.fetchone()[0])
                return operation()
            finally:
                connections["default"].close()
        return pool.submit(worker)

    def assert_blocked(self, pids, result):
        pid = pids.get(timeout=5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_stat_clear_snapshot()")
                cursor.execute("SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", [pid])
                row = cursor.fetchone()
            if row and row[0] == "Lock":
                return
            if result.done():
                break
            time.sleep(0.02)
        self.fail("Concurrent operation did not block on a database row lock.")

    def test_concurrent_attach_commits_before_catalog_delete_and_prevents_cascade(self):
        pids = Queue()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                assign_tag_to_task(task=self.task, tag=self.tag, actor=self.creator)
                result = self.launch(
                    pool, pids, lambda: delete_task_tag(tag=self.tag, actor=self.owner)
                )
                self.assert_blocked(pids, result)
            with self.assertRaisesMessage(DomainError, "Detach it first"):
                result.result(timeout=10)
        self.assertTrue(self.task.tags.filter(pk=self.tag.pk).exists())

    def assert_cascade_waits_for_project_before_touching_comment(self, delete_parent):
        comment = add_comment(task=self.task, author=self.creator, text="Preserve lock order")
        # Hold project/task locks, but no comment row lock yet. With the old
        # collector order, the other transaction locks the comment first and
        # waits for our task lock. Soft deletion here then deadlocks. With
        # parent-first locking the cascade simply waits and can proceed later.
        from tasks.services import lock_task_for_write
        pids = Queue()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                lock_task_for_write(task=self.task)
                result = self.launch(pool, pids, delete_parent)
                self.assert_blocked(pids, result)
                soft_delete_comment(comment=comment, actor=self.creator)
            result.result(timeout=10)
        self.assertFalse(Comment.objects.filter(pk=comment.pk).exists())
        self.assertFalse(Task.objects.filter(pk=self.task.pk).exists())

    def test_project_admin_single_delete_uses_project_first(self):
        def delete():
            model_admin = admin.site._registry[Project]
            req = RequestFactory().post("/")
            req.user = self.owner
            model_admin.delete_model(req, Project.objects.get(pk=self.project.pk))
        project_id = self.project.pk
        self.assert_cascade_waits_for_project_before_touching_comment(delete)
        self.assertFalse(Project.objects.filter(pk=project_id).exists())

    def test_project_admin_bulk_delete_uses_project_first(self):
        project_id = self.project.pk
        def delete():
            model_admin = admin.site._registry[Project]
            req = RequestFactory().post("/")
            req.user = self.owner
            model_admin.delete_queryset(req, Project.objects.filter(pk=project_id))
        self.assert_cascade_waits_for_project_before_touching_comment(delete)
        self.assertFalse(Project.objects.filter(pk=project_id).exists())

    def test_workspace_service_delete_uses_project_first(self):
        workspace_id = self.workspace.pk
        self.assert_cascade_waits_for_project_before_touching_comment(lambda: delete_workspace(
            workspace=Workspace.objects.get(pk=workspace_id), actor=self.owner
        ))
        self.assertFalse(Workspace.objects.filter(pk=workspace_id).exists())

    def test_workspace_admin_bulk_delete_uses_project_first(self):
        workspace_id = self.workspace.pk
        def delete():
            model_admin = admin.site._registry[Workspace]
            req = RequestFactory().post("/")
            req.user = self.owner
            model_admin.delete_queryset(req, Workspace.objects.filter(pk=workspace_id))
        self.assert_cascade_waits_for_project_before_touching_comment(delete)
        self.assertFalse(Workspace.objects.filter(pk=workspace_id).exists())
