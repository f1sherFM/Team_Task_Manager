import hashlib

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

OLD_HEAD = "0005_repair_task_archive_db_default"
NEW_HEAD = "0006_task_url_reservation"
LEGACY_HEAD = "0002_task_tasks_task_project_b78682_idx"
ACTIVITY_HEAD = "0002_activitylog_activity_ac_workspa_d5a040_idx"


def migration_targets(task_head):
    return [("tasks", task_head), ("activity", ACTIVITY_HEAD)]


def migrate_tasks(task_head):
    executor = MigrationExecutor(connection)
    targets = migration_targets(task_head)
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


def expected_digest(workspace_slug, project_slug, task_slug):
    return hashlib.sha256(f"{workspace_slug}/{project_slug}/{task_slug}".encode()).hexdigest()


class TaskUrlReservationMigrationTests(TransactionTestCase):
    def setUp(self):
        self.addCleanup(migrate_tasks, NEW_HEAD)
        self.apps = migrate_tasks(OLD_HEAD)
        self.user = self.apps.get_model("auth", "User").objects.create(username="route-owner")
        self.task = self.apps.get_model("tasks", "Task")
        self.activity = self.apps.get_model("activity", "ActivityLog")
        self.project = self.apps.get_model("projects", "Project")
        self.workspace = self.apps.get_model("workspaces", "Workspace")

    def create_project(self, workspace_slug, project_slug):
        workspace = self.workspace.objects.create(
            owner_id=self.user.pk, name=workspace_slug, slug=workspace_slug
        )
        project = self.project.objects.create(
            workspace_id=workspace.pk, created_by_id=self.user.pk,
            name=project_slug, slug=project_slug,
        )
        return workspace, project

    def create_task(self, project, slug, archived=False):
        return self.task.objects.create(
            project_id=project.pk, created_by_id=self.user.pk,
            title="A title unrelated to the slug", slug=slug, is_archived=archived,
        )

    def record_deleted(self, workspace, metadata, action="task_deleted", target_type="task"):
        self.activity.objects.create(
            workspace_id=workspace.pk, actor_id=self.user.pk, action=action,
            target_type=target_type, target_id="999", metadata=metadata,
        )

    def test_existing_tasks_and_known_deleted_urls_are_backfilled_without_altering_tasks(self):
        workspace, project = self.create_project("first", "project")
        _, other_project = self.create_project("second", "project")
        task = self.create_task(project, "keep", archived=True)
        self.create_task(other_project, "keep")
        tag = self.apps.get_model("tasks", "TaskTag").objects.create(
            workspace_id=workspace.pk, name="Important", slug="important"
        )
        task.tags.add(tag)
        item = self.apps.get_model("tasks", "TaskChecklistItem").objects.create(
            task_id=task.pk, text="Preserve me", is_completed=True
        )
        known_record = {"project_slug": "past-project", "task_slug": "past-task"}
        self.record_deleted(workspace, known_record)
        self.record_deleted(workspace, known_record)  # duplicates are idempotent
        self.record_deleted(workspace, {"project_slug": "project", "task_slug": "keep"})
        self.record_deleted(workspace, {"project_id": 9, "task_title": "Unknown"})
        self.record_deleted(workspace, ["invalid metadata"])
        self.record_deleted(workspace, {"project_slug": "bad/route", "task_slug": "bad"})
        self.record_deleted(
            workspace, {"project_slug": "not-deleted", "task_slug": "other"},
            action="task_created",
        )
        self.record_deleted(
            workspace, {"project_slug": "wrong-type", "task_slug": "other"},
            target_type="project",
        )
        migrated = migrate_tasks(NEW_HEAD)
        reservation = migrated.get_model("tasks", "TaskUrlReservation")
        self.assertSetEqual(
            set(reservation.objects.values_list("url_digest", flat=True)),
            {
                expected_digest("first", "project", "keep"),
                expected_digest("second", "project", "keep"),
                expected_digest("first", "past-project", "past-task"),
            },
        )
        current = migrated.get_model("tasks", "Task").objects.get(pk=task.pk)
        self.assertEqual(current.slug, "keep")
        self.assertEqual(current.title, task.title)
        self.assertTrue(current.is_archived)
        self.assertEqual(list(current.tags.values_list("pk", flat=True)), [tag.pk])
        self.assertTrue(
            migrated.get_model("tasks", "TaskChecklistItem").objects.get(pk=item.pk).is_completed
        )

        # All older model columns remain valid, including INSERTs without
        # is_archived from historical master. This is a schema check only.
        old_apps = MigrationExecutor(connection).loader.project_state(
            migration_targets(LEGACY_HEAD)
        ).apps
        legacy_insert = old_apps.get_model("tasks", "Task").objects.create(
            project_id=project.pk, created_by_id=self.user.pk, title="Legacy", slug="legacy"
        )
        self.assertFalse(
            migrated.get_model("tasks", "Task").objects.get(pk=legacy_insert.pk).is_archived
        )

    def test_digest_reservations_survive_project_and_workspace_cascades(self):
        workspace, project = self.create_project("first", "project")
        self.create_task(project, "task")
        self.record_deleted(workspace, {"project_slug": "old", "task_slug": "gone"})
        migrated = migrate_tasks(NEW_HEAD)
        reservation = migrated.get_model("tasks", "TaskUrlReservation")
        self.assertEqual(
            [field.name for field in reservation._meta.local_fields], ["url_digest"]
        )
        migrated.get_model("projects", "Project").objects.get(pk=project.pk).delete()
        migrated.get_model("workspaces", "Workspace").objects.get(pk=workspace.pk).delete()
        self.assertSetEqual(
            set(reservation.objects.values_list("url_digest", flat=True)),
            {expected_digest("first", "project", "task"), expected_digest("first", "old", "gone")},
        )
