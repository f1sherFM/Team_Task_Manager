"""Task lifecycle, catalog integrity and administrative concurrency regressions."""

import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue

from django.contrib import admin
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connection, connections, transaction
from django.test import Client, RequestFactory, TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from activity.models import ActivityLog
from comments.models import Comment
from comments.services import add_comment, soft_delete_comment
from core.exceptions import DomainError
from core.permissions import can_delete_task
from projects.models import Project
from projects.services import archive_project, create_project, unarchive_project
from tasks.models import Task, TaskTag
from tasks.services import (
    archive_task,
    assign_tag_to_task,
    create_task,
    create_task_tag,
    delete_task,
    delete_task_tag,
    remove_tag_from_task,
    restore_task,
    set_task_tags,
    update_task,
)
from workspaces.models import Membership, MembershipRole, Workspace
from workspaces.services import create_workspace, delete_workspace

User = get_user_model()


class BackendFixture:
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_user(username="round4-owner")
        self.creator = User.objects.create_user(username="round4-creator")
        self.other = User.objects.create_user(username="round4-other")
        self.admin = User.objects.create_user(username="round4-admin")
        self.workspace = create_workspace(owner=self.owner, name="Round Four")
        for user, role in (
            (self.creator, MembershipRole.MEMBER),
            (self.other, MembershipRole.MEMBER),
            (self.admin, MembershipRole.ADMIN),
        ):
            Membership.objects.create(workspace=self.workspace, user=user, role=role)
        self.project = create_project(
            workspace=self.workspace, name="Project", description="", created_by=self.owner
        )
        self.task = self.make_task("Original title")
        self.tag = create_task_tag(workspace=self.workspace, name="Tag", actor=self.owner)
        self.kept_tag = create_task_tag(workspace=self.workspace, name="Keep", actor=self.owner)
        self.url = (
            f"/api/workspaces/{self.workspace.slug}/projects/{self.project.slug}/"
            f"tasks/{self.task.slug}/"
        )

    def make_task(self, title, *, tags=None):
        return create_task(
            project=self.project,
            title=title,
            description="",
            priority="medium",
            due_date=None,
            assignee=None,
            created_by=self.creator,
            tags=tags,
        )

    def assert_no_task_delete_event(self):
        self.assertFalse(ActivityLog.objects.filter(
            workspace=self.workspace, target_type="task", target_id=str(self.task.pk),
            action="task_deleted",
        ).exists())


class DiscussionAndTagDeletionTests(BackendFixture, TestCase):
    def test_foreign_discussion_blocks_member_deletion_and_can_be_archived(self):
        mine = add_comment(task=self.task, author=self.creator, text="My comment")
        theirs = add_comment(task=self.task, author=self.other, text="Keep this discussion")
        self.assertFalse(can_delete_task(task=self.task, user=self.creator))
        log_count = ActivityLog.objects.count()
        with self.assertRaisesMessage(DomainError, "other users' comments"):
            delete_task(task=self.task, actor=self.creator)
        client = APIClient()
        client.force_authenticate(self.creator)
        self.assertEqual(client.delete(self.url).status_code, 403)
        self.assertTrue(Task.objects.filter(pk=self.task.pk).exists())
        self.assertEqual(set(self.task.comments.values_list("pk", flat=True)), {mine.pk, theirs.pk})
        self.assertEqual(ActivityLog.objects.count(), log_count)
        self.assert_no_task_delete_event()
        archive_task(task=self.task, actor=self.creator)
        self.assertEqual(Comment.objects.get(pk=theirs.pk).text, "Keep this discussion")

    def test_retained_deleted_comment_is_not_a_permission_bypass(self):
        theirs = add_comment(task=self.task, author=self.other, text="Other user")
        soft_delete_comment(comment=theirs, actor=self.other)
        with self.assertRaises(DomainError):
            delete_task(task=self.task, actor=self.creator)
        self.assertTrue(Comment.objects.get(pk=theirs.pk).is_deleted)
        self.assert_no_task_delete_event()
        client = APIClient()
        client.force_authenticate(self.admin)
        self.assertEqual(client.delete(self.url).status_code, 204)
        self.assertFalse(Comment.objects.filter(pk=theirs.pk).exists())
        event = ActivityLog.objects.get(
            workspace=self.workspace, target_type="task", target_id=str(self.task.pk),
            action="task_deleted",
        )
        self.assertEqual(event.metadata["comments_deleted"], 1)

    def test_stale_tags_are_domain_errors_and_composite_write_rolls_back(self):
        assign_tag_to_task(task=self.task, tag=self.kept_tag, actor=self.creator)
        stale = TaskTag.objects.get(pk=self.tag.pk)
        delete_task_tag(tag=self.tag, actor=self.owner)
        log_count = ActivityLog.objects.count()
        for operation in (
            lambda: set_task_tags(task=self.task, tags=[stale], actor=self.creator),
            lambda: assign_tag_to_task(task=self.task, tag=stale, actor=self.creator),
            lambda: remove_tag_from_task(task=self.task, tag=stale, actor=self.creator),
            lambda: update_task(
                task=self.task, actor=self.creator, title="Wrong title", tags=[stale]
            ),
            lambda: self.make_task("Wrong task", tags=[stale]),
            lambda: delete_task_tag(tag=stale, actor=self.owner),
        ):
            with self.assertRaisesMessage(DomainError, "Tag no longer exists."):
                operation()
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Original title")
        self.assertEqual(list(self.task.tags.all()), [self.kept_tag])
        self.assertFalse(self.project.tasks.filter(title="Wrong task").exists())
        self.assertEqual(ActivityLog.objects.count(), log_count)


class BackendConcurrencyTests(BackendFixture, TransactionTestCase):
    def setUp(self):
        if connection.vendor != "postgresql":
            self.skipTest("Concurrency regression requires PostgreSQL row locks.")
        super().setUp()

    def launch_api(self, pool, pids, method, data=None):
        def request():
            try:
                with connections["default"].cursor() as cursor:
                    cursor.execute("SET statement_timeout = '15s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    pids.put(cursor.fetchone()[0])
                client = APIClient()
                client.force_authenticate(self.creator)
                if method == "delete":
                    response = client.delete(self.url)
                else:
                    response = client.patch(self.url, data, format="json")
                return response.status_code, getattr(response, "data", None)
            finally:
                connections["default"].close()
        return pool.submit(request)

    def assert_worker_blocked(self, pids, result):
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
        self.fail("Concurrent request did not wait for the domain row lock.")

    def test_comment_committing_after_api_permission_check_blocks_delete(self):
        pids = Queue()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                comment = add_comment(task=self.task, author=self.other, text="Concurrent note")
                result = self.launch_api(pool, pids, "delete")
                self.assert_worker_blocked(pids, result)
            status, body = result.result(timeout=10)
        self.assertEqual(status, 403, body)
        self.assertEqual(Comment.objects.get(pk=comment.pk).text, "Concurrent note")
        self.assertTrue(Task.objects.filter(pk=self.task.pk).exists())
        self.assert_no_task_delete_event()

    def test_admin_comment_committing_after_api_permission_check_blocks_delete(self):
        staff = self.other
        staff.is_staff = True
        staff.save(update_fields=["is_staff"])
        staff.user_permissions.add(Permission.objects.get(codename="add_comment"))
        self.client.force_login(staff)
        pids = Queue()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                # Exercise the actual admin POST; its domain lock must live
                # until this enclosing transaction commits the foreign comment.
                response = self.client.post(reverse("admin:comments_comment_add"), {
                    "task": self.task.pk, "text": "Concurrent admin note",
                })
                self.assertEqual(response.status_code, 302)
                comment = Comment.objects.get(task=self.task, author=staff)
                result = self.launch_api(pool, pids, "delete")
                self.assert_worker_blocked(pids, result)
            status, body = result.result(timeout=10)
        self.assertEqual(status, 403, body)
        self.assertEqual(Comment.objects.get(pk=comment.pk).text, "Concurrent admin note")
        self.assertTrue(Task.objects.filter(pk=self.task.pk).exists())
        self.assert_no_task_delete_event()

    def test_admin_add_waits_for_task_delete_then_returns_form_error(self):
        staff = self.other
        staff.is_staff = True
        staff.save(update_fields=["is_staff"])
        staff.user_permissions.add(Permission.objects.get(codename="add_comment"))
        pids = Queue()
        task_pk = self.task.pk

        def post_admin_comment():
            try:
                with connections["default"].cursor() as cursor:
                    cursor.execute("SET statement_timeout = '15s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    pids.put(cursor.fetchone()[0])
                client = Client()
                client.force_login(staff)
                return client.post(reverse("admin:comments_comment_add"), {
                    "task": task_pk, "text": "No surviving task",
                })
            finally:
                connections["default"].close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                delete_task(task=self.task, actor=self.creator)
                result = pool.submit(post_admin_comment)
                self.assert_worker_blocked(pids, result)
            response = result.result(timeout=10)
        self.assertContains(response, "Task no longer exists.")
        self.assertFalse(Task.objects.filter(pk=task_pk).exists())
        self.assertFalse(Comment.objects.filter(text="No surviving task").exists())

    def test_tag_deleted_after_serializer_lookup_returns_400_not_500(self):
        tag_pk = self.tag.pk
        assign_tag_to_task(task=self.task, tag=self.kept_tag, actor=self.creator)
        pids = Queue()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                delete_task_tag(tag=self.tag, actor=self.owner)
                result = self.launch_api(pool, pids, "patch", {
                    "title": "Wrong title", "tag_ids": [tag_pk],
                })
                self.assert_worker_blocked(pids, result)
            status, body = result.result(timeout=10)
        self.assertEqual(status, 400, body)
        self.assertIn("Tag no longer exists.", str(body))
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Original title")
        self.assertEqual(list(self.task.tags.all()), [self.kept_tag])
        self.assertFalse(TaskTag.objects.filter(pk=tag_pk).exists())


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



class CommentAdminReleaseTests(BackendFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.other.is_staff = True
        self.other.save(update_fields=["is_staff"])
        self.other.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="comments", content_type__model="comment",
        ))
        self.client.force_login(self.other)
        self.add_url = reverse("admin:comments_comment_add")
        self.list_url = reverse("admin:comments_comment_changelist")

    def test_add_uses_authenticated_author_and_records_domain_and_admin_audits(self):
        response = self.client.post(self.add_url, {
            "task": self.task.pk, "text": "Admin note",
            "author": self.creator.pk, "is_deleted": "on",
        })
        self.assertEqual(response.status_code, 302)
        comment = Comment.objects.get(task=self.task)
        self.assertEqual(comment.author, self.other)
        self.assertFalse(comment.is_deleted)
        self.assertTrue(ActivityLog.objects.filter(
            workspace=self.workspace, actor=self.other,
            target_type="comment", target_id=str(comment.pk), action="comment_added",
        ).exists())
        self.assertTrue(LogEntry.objects.filter(
            user=self.other, object_id=str(comment.pk),
        ).exists())

    def test_existing_comment_cannot_be_reparented_reauthored_or_hard_deleted(self):
        comment = add_comment(task=self.task, author=self.other, text="Keep note")
        other_task = self.make_task("Other task")
        change_url = reverse("admin:comments_comment_change", args=[comment.pk])
        deleted_url = reverse("admin:comments_comment_delete", args=[comment.pk])
        page = self.client.get(change_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Keep note")
        response = self.client.post(change_url, {
            "task": other_task.pk, "author": self.creator.pk, "text": "Overwrite",
            "is_deleted": "on",
        })
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.post(deleted_url, {"post": "yes"}).status_code, 403)
        self.client.post(self.list_url, {
            "action": "delete_selected", "_selected_action": [comment.pk], "index": "0",
            "post": "yes",
        })
        comment.refresh_from_db()
        self.assertEqual(comment.task, self.task)
        self.assertEqual(comment.author, self.other)
        self.assertEqual(comment.text, "Keep note")
        self.assertFalse(comment.is_deleted)

    def test_soft_delete_action_checks_domain_and_rolls_back_mixed_selection(self):
        mine = add_comment(task=self.task, author=self.other, text="Mine")
        theirs = add_comment(task=self.task, author=self.creator, text="Their note")
        before = LogEntry.objects.filter(user=self.other).count()

        def delete_selected(*comments):
            return self.client.post(self.list_url, {
                "action": "soft_delete_selected_comments", "index": "0",
                "_selected_action": [comment.pk for comment in comments],
            }, follow=True)

        response = delete_selected(mine, theirs)
        self.assertContains(response, "Comment deletion requires author or admin access.")
        mine.refresh_from_db()
        theirs.refresh_from_db()
        self.assertFalse(mine.is_deleted)
        self.assertFalse(theirs.is_deleted)
        self.assertEqual(LogEntry.objects.filter(user=self.other).count(), before)

        response = delete_selected(mine)
        self.assertContains(response, "Selected comments soft-deleted.")
        mine.refresh_from_db()
        self.assertTrue(mine.is_deleted)
        self.assertEqual(mine.text, "")
        self.assertTrue(LogEntry.objects.filter(
            user=self.other, object_id=str(mine.pk), change_message="Soft-deleted comment",
        ).exists())
        self.assertFalse(can_delete_task(task=self.task, user=self.creator))

    def test_nonmember_target_and_archived_task_rejected_by_admin_add(self):
        foreign_workspace = create_workspace(owner=self.owner, name="Unrelated")
        foreign_project = create_project(
            workspace=foreign_workspace, name="Private", description="", created_by=self.owner,
        )
        foreign_task = create_task(
            project=foreign_project, title="Private task", description="", priority="medium",
            due_date=None, assignee=None, created_by=self.owner,
        )
        foreign_comment = add_comment(
            task=foreign_task, author=self.owner, text="Private comment",
        )
        self.assertNotContains(self.client.get(self.add_url), "Private task")
        self.assertNotContains(self.client.get(self.list_url), "Private task")
        self.assertNotEqual(self.client.get(
            reverse("admin:comments_comment_change", args=[foreign_comment.pk]),
        ).status_code, 200)
        response = self.client.post(self.add_url, {"task": foreign_task.pk, "text": "Forbidden"})
        self.assertContains(response, "Select a valid choice")
        archive_task(task=self.task, actor=self.creator)
        response = self.client.post(self.add_url, {"task": self.task.pk, "text": "Forbidden"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Only workspace members can comment on tasks.")
        self.assertFalse(Comment.objects.filter(text="Forbidden").exists())

    def test_workspace_admin_can_soft_delete_other_comment_without_erasing_its_row(self):
        comment = add_comment(task=self.task, author=self.creator, text="Their comment")
        self.admin.is_staff = True
        self.admin.save(update_fields=["is_staff"])
        self.admin.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="comments", content_type__model="comment",
        ))
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(self.list_url, {"q": "Their comment"}), self.task.title)
        result = self.client.post(self.list_url, {
            "action": "soft_delete_selected_comments", "index": "0",
            "_selected_action": [comment.pk],
        }, follow=True)
        self.assertContains(result, "Selected comments soft-deleted.")
        comment.refresh_from_db()
        self.assertTrue(comment.is_deleted)
        self.assertEqual(comment.text, "")
        self.assertNotContains(
            self.client.get(self.list_url, {"q": "Their comment"}), self.task.title,
        )

    def test_view_permission_does_not_grant_soft_delete_action(self):
        comment = add_comment(task=self.task, author=self.other, text="Mine")
        self.other.user_permissions.remove(Permission.objects.get(codename="delete_comment"))
        response = self.client.get(self.list_url)
        self.assertNotContains(response, 'value="soft_delete_selected_comments"')
        self.client.post(self.list_url, {
            "action": "soft_delete_selected_comments", "index": "0",
            "_selected_action": [comment.pk],
        })
        comment.refresh_from_db()
        self.assertFalse(comment.is_deleted)
