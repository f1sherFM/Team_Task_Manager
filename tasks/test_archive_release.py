import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue

from django.contrib.auth import get_user_model
from django.db import connection, connections, transaction
from django.test import TestCase, TransactionTestCase

from activity.models import ActivityLog
from comments.services import add_comment, soft_delete_comment
from core.exceptions import DomainError
from core.templatetags.core_tags import can_user_drag_task_cached
from projects.services import archive_project, create_project
from tasks.models import Task, TaskStatus
from tasks.services import (
    add_checklist_item,
    archive_task,
    assign_tag_to_task,
    assign_task,
    change_task_status,
    create_task,
    create_task_tag,
    delete_checklist_item,
    remove_tag_from_task,
    reorder_checklist_items,
    set_task_tags,
    toggle_checklist_item,
    update_checklist_item,
    update_task,
    update_task_details,
)
from workspaces.models import Membership, MembershipRole
from workspaces.services import create_workspace

User = get_user_model()


def _create_task(project, actor, title):
    return create_task(
        project=project,
        title=title,
        description="",
        priority="medium",
        due_date=None,
        assignee=None,
        created_by=actor,
    )


class ArchivedWriteRegressionTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="archive-owner")
        self.member = User.objects.create_user(username="archive-member")
        self.workspace = create_workspace(owner=self.owner, name="Archive race workspace")
        Membership.objects.create(
            workspace=self.workspace, user=self.member, role=MembershipRole.MEMBER
        )
        self.project = create_project(
            workspace=self.workspace, name="Archive project", description="", created_by=self.owner
        )
        self.task = _create_task(self.project, self.owner, "Keep this title")
        self.tag = create_task_tag(workspace=self.workspace, name="Keep tag", actor=self.owner)
        self.other_tag = create_task_tag(
            workspace=self.workspace, name="Other tag", actor=self.owner
        )
        assign_tag_to_task(task=self.task, tag=self.tag, actor=self.owner)
        self.item = add_checklist_item(task=self.task, text="Keep checklist", actor=self.owner)
        self.comment = add_comment(task=self.task, author=self.owner, text="Keep comment")

    def test_all_writes_reject_the_stale_active_task_snapshot(self):
        stale = Task.objects.select_related("project__workspace").get(pk=self.task.pk)
        self.assertFalse(stale.is_archived)
        archive_task(task=self.task, actor=self.owner)
        log_count = ActivityLog.objects.count()

        writes = {
            "status": lambda: change_task_status(
                task=stale, status=TaskStatus.DONE, actor=self.owner
            ),
            "details": lambda: update_task_details(
                task=stale, title="Wrong title", actor=self.owner
            ),
            "composite": lambda: update_task(
                task=stale, title="Wrong title", status=TaskStatus.DONE, actor=self.owner
            ),
            "assign": lambda: assign_task(task=stale, assignee=self.member, actor=self.owner),
            "add tag": lambda: assign_tag_to_task(
                task=stale, tag=self.other_tag, actor=self.owner
            ),
            "remove tag": lambda: remove_tag_from_task(
                task=stale, tag=self.tag, actor=self.owner
            ),
            "replace tags": lambda: set_task_tags(
                task=stale, tags=[self.other_tag], actor=self.owner
            ),
            "add item": lambda: add_checklist_item(
                task=stale, text="Wrong item", actor=self.owner
            ),
            "update item": lambda: update_checklist_item(
                item=self.item, text="Wrong text", actor=self.owner
            ),
            "toggle item": lambda: toggle_checklist_item(item=self.item, actor=self.owner),
            "delete item": lambda: delete_checklist_item(item=self.item, actor=self.owner),
            "reorder": lambda: reorder_checklist_items(
                task=stale, item_ids=[self.item.pk], actor=self.owner
            ),
            "new comment": lambda: add_comment(task=stale, author=self.owner, text="Wrong note"),
            "delete comment": lambda: soft_delete_comment(comment=self.comment, actor=self.owner),
        }
        for label, write in writes.items():
            with self.subTest(operation=label), self.assertRaises(DomainError):
                write()

        self.task.refresh_from_db()
        self.item.refresh_from_db()
        self.comment.refresh_from_db()
        self.assertTrue(self.task.is_archived)
        self.assertEqual(self.task.title, "Keep this title")
        self.assertEqual(self.task.status, TaskStatus.TODO)
        self.assertIsNone(self.task.assignee_id)
        self.assertEqual(list(self.task.tags.all()), [self.tag])
        self.assertEqual(self.task.checklist_items.count(), 1)
        self.assertEqual(self.item.text, "Keep checklist")
        self.assertFalse(self.item.is_completed)
        self.assertEqual(self.comment.text, "Keep comment")
        self.assertEqual(self.task.comments.count(), 1)
        self.assertEqual(ActivityLog.objects.count(), log_count)

    def test_create_and_update_recheck_stale_project_archive(self):
        stale = Task.objects.select_related("project__workspace").get(pk=self.task.pk)
        stale_project = stale.project
        archive_project(project=self.project, actor=self.owner)
        self.assertFalse(stale_project.is_archived)
        with self.assertRaises(DomainError):
            _create_task(stale_project, self.owner, "Wrong task")
        with self.assertRaises(DomainError):
            change_task_status(task=stale, status=TaskStatus.DONE, actor=self.owner)
        self.assertEqual(self.project.tasks.count(), 1)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, TaskStatus.TODO)

    def test_long_colliding_slug_respects_the_field_limit(self):
        first = create_task_tag(
            workspace=self.workspace, name="a" * 49, actor=self.owner
        )
        second = create_task_tag(
            workspace=self.workspace, name="a" * 49 + "!", actor=self.owner
        )
        self.assertNotEqual(first.slug, second.slug)
        self.assertEqual(len(second.slug), 50)
        self.assertTrue(second.slug.endswith("-2"))

    def test_drag_permission_reuses_membership_without_cross_workspace_access(self):
        from django.test import RequestFactory

        assigned = assign_task(task=self.task, assignee=self.member, actor=self.owner)
        unassigned = _create_task(self.project, self.owner, "Unassigned")
        cards = {
            task.pk: task
            for task in Task.objects.select_related("project__workspace").filter(
                pk__in=[assigned.pk, unassigned.pk]
            )
        }
        request = RequestFactory().get("/")
        request.user = self.member
        context = {"request": request}
        with self.assertNumQueries(1):
            self.assertTrue(can_user_drag_task_cached(context, cards[assigned.pk]))
            self.assertFalse(can_user_drag_task_cached(context, cards[unassigned.pk]))
            self.assertTrue(can_user_drag_task_cached(context, cards[assigned.pk]))

        foreign_owner = User.objects.create_user(username="foreign-drag")
        foreign_workspace = create_workspace(owner=foreign_owner, name="Foreign")
        foreign_project = create_project(
            workspace=foreign_workspace, name="Hidden", description="", created_by=foreign_owner
        )
        foreign_task = _create_task(foreign_project, foreign_owner, "Hidden")
        # A stale/invalid assignee alone must never establish access in another workspace.
        Task.objects.filter(pk=foreign_task.pk).update(assignee=self.member)
        foreign = Task.objects.select_related("project__workspace").get(pk=foreign_task.pk)
        self.assertFalse(can_user_drag_task_cached(context, foreign))


class ArchivedWritePostgreSQLRaceTests(TransactionTestCase):
    def test_status_request_waits_for_archive_commit_then_refuses_write(self):
        if connection.vendor != "postgresql":
            self.skipTest("Requires PostgreSQL row locks and pg_stat_activity.")
        owner = User.objects.create_user(username="archive-thread-owner")
        workspace = create_workspace(owner=owner, name="Concurrent workspace")
        project = create_project(
            workspace=workspace, name="Concurrent project", description="", created_by=owner
        )
        task = _create_task(project, owner, "Concurrent task")
        stale = Task.objects.get(pk=task.pk)
        pids = Queue()

        def run_status_write():
            try:
                with connections["default"].cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    pids.put(cursor.fetchone()[0])
                try:
                    change_task_status(task=stale, status=TaskStatus.DONE, actor=owner)
                except DomainError as exc:
                    return str(exc)
                return "unexpected success"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                archive_task(task=task, actor=owner)
                result = executor.submit(run_status_write)
                pid = pids.get(timeout=10)
                deadline = time.monotonic() + 10
                blocked = False
                while time.monotonic() < deadline:
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT pg_stat_clear_snapshot()")
                        cursor.execute(
                            "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s",
                            [pid],
                        )
                        row = cursor.fetchone()
                    if row and row[0] == "Lock":
                        blocked = True
                        break
                    if result.done():
                        break
                    time.sleep(0.02)
                self.assertTrue(blocked, "Status write must wait on the archive lock.")
            self.assertIn("Archived tasks", result.result(timeout=10))

        task.refresh_from_db()
        self.assertTrue(task.is_archived)
        self.assertEqual(task.status, TaskStatus.TODO)
        self.assertFalse(
            ActivityLog.objects.filter(
                target_type="task", target_id=str(task.pk), action="task_status_changed"
            ).exists()
        )
