"""Regressions for workspace-isolated, transactional task administration."""

from unittest.mock import patch

from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activity.models import ActivityLog
from core.exceptions import DomainError
from projects.services import archive_project, create_project
from tasks.admin import TaskAdminForm
from tasks.admin_services import bulk_delete_checklist_items, bulk_delete_tasks
from tasks.models import Task, TaskChecklistItem, TaskStatus, TaskTag
from tasks.services import add_checklist_item, archive_task, create_task, create_task_tag
from workspaces.models import Membership, MembershipRole
from workspaces.services import create_workspace

User = get_user_model()


class TaskAdminReleaseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user(username="release_staff", is_staff=True)
        cls.staff.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="tasks",
                content_type__model__in=("task", "tasktag", "taskchecklistitem"),
            )
        )
        cls.outside = User.objects.create_user(username="other_workspace_owner")
        cls.foreign_only_user = User.objects.create_user(username="foreign_only_user")
        cls.own = create_workspace(owner=cls.staff, name="Visible Workspace")
        cls.other = create_workspace(owner=cls.outside, name="Hidden Workspace")
        Membership.objects.create(
            workspace=cls.other, user=cls.foreign_only_user, role=MembershipRole.MEMBER
        )
        cls.member_workspace = create_workspace(owner=cls.outside, name="Joined Workspace")
        Membership.objects.create(
            workspace=cls.member_workspace, user=cls.staff, role=MembershipRole.MEMBER
        )
        cls.project = create_project(
            workspace=cls.own, name="Visible Project", description="", created_by=cls.staff
        )
        cls.project2 = create_project(
            workspace=cls.own, name="Second Visible Project", description="", created_by=cls.staff
        )
        cls.member_project = create_project(
            workspace=cls.member_workspace,
            name="Joined Project",
            description="",
            created_by=cls.outside,
        )
        cls.other_project = create_project(
            workspace=cls.other, name="Hidden Project", description="", created_by=cls.outside
        )
        cls.task = cls._create_task(cls.project, "Visible Task", cls.staff)
        cls.foreign_task = cls._create_task(cls.other_project, "Hidden Task", cls.outside)
        cls.tag = create_task_tag(workspace=cls.own, name="Visible Tag", actor=cls.staff)
        cls.foreign_tag = create_task_tag(workspace=cls.other, name="Hidden Tag", actor=cls.outside)
        cls.joined_tag = create_task_tag(
            workspace=cls.member_workspace, name="Joined Tag", actor=cls.outside
        )
        cls.item = add_checklist_item(task=cls.task, text="Visible Checklist", actor=cls.staff)
        cls.foreign_item = add_checklist_item(
            task=cls.foreign_task, text="Hidden Checklist", actor=cls.outside
        )

    @staticmethod
    def _create_task(project, title, actor):
        return create_task(
            project=project,
            title=title,
            description="",
            priority="medium",
            due_date=None,
            assignee=None,
            created_by=actor,
        )

    def setUp(self):
        self.client.force_login(self.staff)

    def _get_admin_list(self, model):
        return reverse(f"admin:tasks_{model._meta.model_name}_changelist")

    def _get_admin_change(self, obj):
        return reverse(f"admin:tasks_{obj._meta.model_name}_change", args=[obj.pk])

    def _get_admin_add(self, model):
        return reverse(f"admin:tasks_{model._meta.model_name}_add")

    def _task_post(self, *, title="Updated Task", status=TaskStatus.TODO, inline_count=0, **extra):
        return {
            "project": self.project.pk,
            "title": title,
            "description": "",
            "priority": "medium",
            "status": status,
            "tags": [],
            "checklist_items-TOTAL_FORMS": str(inline_count),
            "checklist_items-INITIAL_FORMS": "0",
            "checklist_items-MIN_NUM_FORMS": "0",
            "checklist_items-MAX_NUM_FORMS": "1000",
            "_save": "Save",
            **extra,
        }

    def test_scoped_changelists_filters_and_object_details(self):
        for model, visible, foreign, hidden_text in (
            (Task, self.task, self.foreign_task, "Hidden Project"),
            (TaskTag, self.tag, self.foreign_tag, "Hidden Workspace"),
            (TaskChecklistItem, self.item, self.foreign_item, "Hidden Checklist"),
        ):
            with self.subTest(model=model._meta.model_name):
                response = self.client.get(self._get_admin_list(model))
                self.assertEqual(response.status_code, 200)
                self.assertIn(visible, list(response.context["cl"].result_list))
                self.assertNotIn(foreign, list(response.context["cl"].result_list))
                self.assertNotContains(response, hidden_text)

                response = self.client.get(self._get_admin_change(foreign), follow=True)
                self.assertIn(response.status_code, (200, 403, 404))
                self.assertNotContains(response, str(foreign), status_code=response.status_code)

                response = self.client.get(self._get_admin_change(visible))
                self.assertEqual(response.status_code, 200)

    def test_superuser_does_not_bypass_tenant_scope(self):
        superuser = User.objects.create_superuser(username="release_super", password="secret")
        self.client.force_login(superuser)
        for model in (Task, TaskTag, TaskChecklistItem):
            with self.subTest(model=model._meta.model_name):
                response = self.client.get(self._get_admin_list(model))
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.context["cl"].result_list)

    def test_related_add_form_choices_are_scoped(self):
        for model, field_name, allowed, forbidden in (
            (TaskTag, "workspace", self.own, self.other),
            (TaskChecklistItem, "task", self.task, self.foreign_task),
            (Task, "project", self.project, self.other_project),
            (Task, "tags", self.tag, self.foreign_tag),
            (Task, "assignee", self.staff, self.foreign_only_user),
        ):
            with self.subTest(model=model._meta.model_name, field=field_name):
                response = self.client.get(self._get_admin_add(model))
                self.assertEqual(response.status_code, 200)
                field = response.context["adminform"].form.fields[field_name]
                self.assertIn(allowed, field.queryset)
                self.assertNotIn(forbidden, field.queryset)

    def test_crafted_foreign_related_ids_are_rejected(self):
        for model, data, field_name in (
            (TaskTag, {"workspace": self.other.pk, "name": "Intrusion", "color": "#112233"},
             "workspace"),
            (TaskChecklistItem, {"task": self.foreign_task.pk, "text": "Intrusion"}, "task"),
            (Task, self._task_post(title="Intrusion", project=self.other_project.pk), "project"),
        ):
            with self.subTest(model=model._meta.model_name):
                response = self.client.post(self._get_admin_add(model), data)
                self.assertEqual(response.status_code, 200)
                self.assertIn(field_name, response.context["adminform"].form.errors)
        self.assertFalse(TaskTag.objects.filter(name="Intrusion").exists())
        self.assertFalse(TaskChecklistItem.objects.filter(text="Intrusion").exists())
        self.assertFalse(Task.objects.filter(title="Intrusion").exists())

    def test_initial_status_choice_is_written(self):
        response = self.client.post(
            self._get_admin_add(Task),
            self._task_post(title="New In Progress", status=TaskStatus.IN_PROGRESS),
        )
        self.assertEqual(response.status_code, 302)
        task = Task.objects.get(title="New In Progress")
        self.assertEqual(task.status, TaskStatus.IN_PROGRESS)
        self.assertTrue(
            ActivityLog.objects.filter(
                target_id=str(task.pk), action="task_status_changed"
            ).exists()
        )

    def test_task_project_is_immutable_and_not_an_editable_control(self):
        data = self._task_post(title="Still Here", project=self.project2.pk)
        form = TaskAdminForm(instance=self.task, data=data)
        self.assertFalse(form.is_valid())
        self.assertIn("project", form.errors)
        response = self.client.get(self._get_admin_change(self.task))
        self.assertNotIn("project", response.context["adminform"].form.fields)
        response = self.client.post(self._get_admin_change(self.task), data)
        self.assertEqual(response.status_code, 302)
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Still Here")
        self.assertEqual(self.task.project_id, self.project.pk)

    def test_domain_rejection_returns_bound_form_without_mutation(self):
        response = self.client.post(
            self._get_admin_add(Task),
            self._task_post(
                title="Member Status Denied",
                status=TaskStatus.DONE,
                project=self.member_project.pk,
            ),
        )
        self.assertEqual(response.status_code, 200)
        form = response.context["adminform"].form
        self.assertIn("Status change requires admin access", str(form.non_field_errors()))
        self.assertEqual(form["title"].value(), "Member Status Denied")
        self.assertFalse(Task.objects.filter(title="Member Status Denied").exists())

    def test_deleted_new_inline_is_not_created_and_regular_inline_is_saved(self):
        response = self.client.post(
            self._get_admin_change(self.task),
            self._task_post(
                inline_count=3,
                **{
                    "checklist_items-INITIAL_FORMS": "1",
                    "checklist_items-0-id": str(self.item.pk),
                    "checklist_items-0-task": str(self.task.pk),
                    "checklist_items-0-text": self.item.text,
                    "checklist_items-0-DELETE": "on",
                    "checklist_items-1-text": "Cancelled step",
                    "checklist_items-1-DELETE": "on",
                    "checklist_items-2-text": "Keep step",
                },
            ),
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            list(self.task.checklist_items.values_list("text", flat=True)), ["Keep step"]
        )
        self.assertFalse(
            ActivityLog.objects.filter(
                action="checklist_item_added", metadata__text="Cancelled step"
            ).exists()
        )

    def test_late_inline_failure_rolls_back_task_update_and_audit(self):
        before = ActivityLog.objects.count()
        data = self._task_post(
            title="Preserve my edit",
            status=TaskStatus.IN_PROGRESS,
            inline_count=2,
            **{
                "checklist_items-INITIAL_FORMS": "1",
                "checklist_items-0-id": str(self.item.pk),
                "checklist_items-0-task": str(self.task.pk),
                "checklist_items-0-text": self.item.text,
                "checklist_items-1-text": "New checklist step",
            },
        )
        with patch(
            "tasks.admin.add_checklist_item", side_effect=DomainError("Inline permission changed")
        ):
            response = self.client.post(self._get_admin_change(self.task), data)
        self.assertEqual(response.status_code, 200)
        form = response.context["adminform"].form
        self.assertIn("Inline permission changed", str(form.non_field_errors()))
        self.assertEqual(form["title"].value(), "Preserve my edit")
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Visible Task")
        self.assertEqual(self.task.status, TaskStatus.TODO)
        self.assertEqual(ActivityLog.objects.count(), before)
        self.assertFalse(TaskChecklistItem.objects.filter(text="New checklist step").exists())

    def _assert_bulk_rejection_is_atomic(self, model, first, second, expected_error):
        before_domain_audit = ActivityLog.objects.count()
        before_admin_audit = LogEntry.objects.filter(action_flag=DELETION).count()
        response = self.client.post(
            self._get_admin_list(model),
            {"action": "delete_selected", "_selected_action": [first.pk, second.pk], "post": "yes"},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, expected_error)
        self.assertTrue(model.objects.filter(pk=first.pk).exists())
        self.assertTrue(model.objects.filter(pk=second.pk).exists())
        self.assertEqual(ActivityLog.objects.count(), before_domain_audit)
        self.assertEqual(LogEntry.objects.filter(action_flag=DELETION).count(), before_admin_audit)

    def test_mixed_task_delete_rolls_back_first_task_cascade_and_audit(self):
        archive = self._create_task(self.project2, "Project archived task", self.staff)
        archive_project(project=self.project2, actor=self.staff)
        self._assert_bulk_rejection_is_atomic(
            Task, self.task, archive, "Tasks cannot be changed in archived projects"
        )
        self.assertTrue(TaskChecklistItem.objects.filter(pk=self.item.pk).exists())

    def test_mixed_tag_delete_rolls_back_first_tag_and_audit(self):
        # Unused tag is individually deletable, but the second selected tag
        # fails the domain permission check after the first deletion.
        self._assert_bulk_rejection_is_atomic(
            TaskTag, self.tag, self.joined_tag, "Only workspace admins can manage tags"
        )

    def test_mixed_tag_delete_preserves_attached_tag_and_rolls_back_unused_tag(self):
        attached = create_task_tag(workspace=self.own, name="Attached", actor=self.staff)
        self.task.tags.add(attached)
        # First selected unused tag is deletable, but the second attached tag
        # may not be cascaded. The entire batch must roll back.
        self._assert_bulk_rejection_is_atomic(
            TaskTag, self.tag, attached, "Detach it first"
        )
        self.assertTrue(self.task.tags.filter(pk=attached.pk).exists())

    def test_mixed_checklist_delete_rolls_back_first_item_and_audit(self):
        archived_task = self._create_task(self.project, "Archived checklist task", self.staff)
        second = add_checklist_item(task=archived_task, text="Blocked step", actor=self.staff)
        archive_task(task=archived_task, actor=self.staff)
        self._assert_bulk_rejection_is_atomic(
            TaskChecklistItem, self.item, second, "Permission denied to update task checklist"
        )

    def test_valid_batch_deletes_all_and_emits_domain_audit(self):
        second = add_checklist_item(task=self.task, text="Next step", actor=self.staff)
        response = self.client.post(
            self._get_admin_list(TaskChecklistItem),
            {
                "action": "delete_selected",
                "_selected_action": [self.item.pk, second.pk],
                "post": "yes",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(TaskChecklistItem.objects.filter(pk__in=[self.item.pk, second.pk]))
        self.assertEqual(
            ActivityLog.objects.filter(
                action="checklist_item_deleted", target_id=str(self.task.pk)
            ).count(),
            2,
        )

    def test_batch_checklist_removal_normalizes_survivors_once(self):
        items = [self.item] + [
            add_checklist_item(task=self.task, text=f"Step {i}", actor=self.staff)
            for i in range(1, 21)
        ]
        selected = items[:10]
        with CaptureQueriesContext(connection) as queries:
            bulk_delete_checklist_items(items=reversed(selected), actor=self.staff)
        survivors = list(self.task.checklist_items.order_by("position", "id"))
        self.assertEqual([item.pk for item in survivors], [item.pk for item in items[10:]])
        self.assertEqual([item.position for item in survivors], list(range(11)))
        updates = [
            q["sql"] for q in queries.captured_queries
            if q["sql"].startswith('UPDATE "tasks_taskchecklistitem"')
        ]
        self.assertEqual(len(updates), len(survivors))
        logs = ActivityLog.objects.filter(
            action="checklist_item_deleted", target_id=str(self.task.pk)
        ).order_by("pk")
        self.assertEqual(
            [log.metadata["item_id"] for log in logs], [item.pk for item in selected]
        )

    def test_single_delete_domain_failure_is_not_a_server_error(self):
        response = self.client.post(
            reverse("admin:tasks_tasktag_delete", args=[self.joined_tag.pk]),
            {"post": "yes"},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Only workspace admins can manage tags")
        self.assertTrue(TaskTag.objects.filter(pk=self.joined_tag.pk).exists())

    def test_multi_project_delete_uses_the_same_global_lock_order(self):
        # IDs interleave project order: a P2 task is created before the P1 task.
        later_project_task = self._create_task(self.project2, "Project two", self.staff)
        earlier_project_task = self._create_task(self.project, "Project one", self.staff)
        later_item = add_checklist_item(
            task=later_project_task, text="Project two item", actor=self.staff
        )
        earlier_item = add_checklist_item(
            task=earlier_project_task, text="Project one item", actor=self.staff
        )
        expected_order = [str(earlier_project_task.pk), str(later_project_task.pk)]

        bulk_delete_checklist_items(items=[later_item, earlier_item], actor=self.staff)
        bulk_delete_tasks(tasks=[later_project_task, earlier_project_task], actor=self.staff)
        for action in ("checklist_item_deleted", "task_deleted"):
            self.assertEqual(
                list(
                    ActivityLog.objects.filter(action=action, target_id__in=expected_order)
                    .order_by("pk")
                    .values_list("target_id", flat=True)
                ),
                expected_order,
            )
