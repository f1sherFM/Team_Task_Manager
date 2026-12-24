from copy import copy
from unittest import skipUnless

from django.core.management import call_command
from django.db import IntegrityError, OperationalError, connection, models, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.test import TransactionTestCase

PRE_RELEASE = "0002_task_tasks_task_project_b78682_idx"
FIRST_RELEASE = "0003_task_is_archived_taskchecklistitem_tasktag_task_tags_and_more"
ORIGINAL_HEAD = "0004_tasktag_unique_tag_name_ci_per_workspace"
REPAIRED_HEAD = "0005_repair_task_archive_db_default"
CURRENT_HEAD = "0006_task_url_reservation"


def migrate_tasks(name):
    targets = [("tasks", name)]
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


def create_legacy_fixture(apps):
    user = apps.get_model("auth", "User").objects.create(username="legacy-operator")
    workspace = apps.get_model("workspaces", "Workspace").objects.create(
        name="Legacy workspace", slug="legacy-workspace", owner_id=user.id
    )
    project = apps.get_model("projects", "Project").objects.create(
        name="Legacy project", slug="legacy-project", workspace_id=workspace.id,
        created_by_id=user.id,
    )
    return apps.get_model("tasks", "Task"), user, workspace, project


def create_old_task(legacy_task, user, project, slug):
    # The master/0002 ORM does not know the new is_archived column, so this
    # INSERT exercises the compatibility contract at the database boundary.
    return legacy_task.objects.create(
        project_id=project.id, created_by_id=user.id, title=slug, slug=slug
    )


class ArchiveDefaultRolloutTests(TransactionTestCase):
    def setUp(self):
        self.addCleanup(migrate_tasks, CURRENT_HEAD)
        self.legacy_apps = migrate_tasks(PRE_RELEASE)
        self.legacy_task, self.user, self.workspace, self.project = create_legacy_fixture(
            self.legacy_apps
        )

    def old_insert(self, slug):
        return create_old_task(self.legacy_task, self.user, self.project, slug)

    def test_fresh_migration_preserves_preexisting_and_legacy_inserts_immediately(self):
        before = self.old_insert("before-release")
        release_apps = migrate_tasks(FIRST_RELEASE)
        release_task = release_apps.get_model("tasks", "Task")

        self.assertFalse(release_task.objects.get(pk=before.pk).is_archived)
        during = self.old_insert("during-rollout")
        self.assertFalse(release_task.objects.get(pk=during.pk).is_archived)

        repaired_apps = migrate_tasks(REPAIRED_HEAD)
        repaired_task = repaired_apps.get_model("tasks", "Task")
        after = self.old_insert("after-release")
        self.assertFalse(repaired_task.objects.get(pk=after.pk).is_archived)

    def test_repair_existing_schema_keeps_archived_tasks_and_v2_relations(self):
        before = self.old_insert("before-release")
        release_apps = migrate_tasks(ORIGINAL_HEAD)
        task_model = release_apps.get_model("tasks", "Task")
        task = task_model.objects.get(pk=before.pk)
        task.is_archived = True
        task.save(update_fields=["is_archived"])
        tag = release_apps.get_model("tasks", "TaskTag").objects.create(
            workspace_id=self.workspace.id, name="Important", slug="important"
        )
        task.tags.add(tag)
        item = release_apps.get_model("tasks", "TaskChecklistItem").objects.create(
            task_id=task.id, text="Preserve this", is_completed=True
        )

        # Reproduce the *physical* schema of the originally shipped development
        # migrations, while leaving their migration recorder rows applied.
        new_field = task_model._meta.get_field("is_archived")
        old_field = copy(new_field)
        old_field.db_default = models.NOT_PROVIDED
        with connection.schema_editor() as schema_editor:
            schema_editor.alter_field(task_model, new_field, old_field)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.old_insert("failing-without-default")

        repaired_apps = migrate_tasks(REPAIRED_HEAD)
        repaired_task_model = repaired_apps.get_model("tasks", "Task")
        preserved_task = repaired_task_model.objects.get(pk=task.pk)
        self.assertTrue(preserved_task.is_archived)
        self.assertEqual(list(preserved_task.tags.values_list("pk", flat=True)), [tag.pk])
        preserved_item = repaired_apps.get_model("tasks", "TaskChecklistItem").objects.get(
            pk=item.pk
        )
        self.assertEqual(preserved_item.text, "Preserve this")
        self.assertTrue(preserved_item.is_completed)
        legacy_after = self.old_insert("legacy-writer-after-repair")
        self.assertFalse(repaired_task_model.objects.get(pk=legacy_after.pk).is_archived)

        # Reversing 0005 alone is harmless: the default remains, as it is
        # also part of corrected 0003. Never reverse 0003 on live data.
        rolled_back_apps = migrate_tasks(ORIGINAL_HEAD)
        legacy_again = self.old_insert("legacy-writer-after-repair-reverse")
        self.assertFalse(
            rolled_back_apps.get_model("tasks", "Task").objects.get(pk=legacy_again.pk).is_archived
        )


@skipUnless(connection.vendor == "postgresql", "PostgreSQL-specific lock wait regression")
class DeploymentMigrationTimeoutTests(TransactionTestCase):
    def test_migration_lock_timeout_fails_then_retries_on_same_database(self):
        self.addCleanup(migrate_tasks, CURRENT_HEAD)
        migrate_tasks(PRE_RELEASE)
        blocker = connection.copy(alias="migration_lock_holder")
        try:
            blocker.set_autocommit(False)
            with blocker.cursor() as cursor:
                cursor.execute("LOCK TABLE tasks_task IN ACCESS SHARE MODE")

            with self.assertRaises(OperationalError) as error:
                call_command("migrate_for_deploy", "tasks", interactive=False, verbosity=0)
            self.assertEqual(error.exception.__cause__.sqlstate, "55P03")
        finally:
            blocker.rollback()
            blocker.close()

        self.assertNotIn(
            ("tasks", FIRST_RELEASE), MigrationRecorder(connection).applied_migrations()
        )
        call_command("migrate_for_deploy", "tasks", interactive=False, verbosity=0)
        self.assertIn(("tasks", REPAIRED_HEAD), MigrationRecorder(connection).applied_migrations())
