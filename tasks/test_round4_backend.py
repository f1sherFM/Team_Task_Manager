"""Release regressions for discussion ownership and concurrent tag lifecycle."""

import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue

from django.contrib.auth import get_user_model
from django.db import connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from activity.models import ActivityLog
from comments.models import Comment
from comments.services import add_comment, soft_delete_comment
from core.exceptions import DomainError
from core.permissions import can_delete_task
from projects.services import create_project
from tasks.models import Task, TaskTag
from tasks.services import (
    archive_task,
    assign_tag_to_task,
    create_task,
    create_task_tag,
    delete_task,
    delete_task_tag,
    remove_tag_from_task,
    set_task_tags,
    update_task,
)
from workspaces.models import Membership, MembershipRole
from workspaces.services import create_workspace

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
