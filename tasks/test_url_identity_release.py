from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient

from activity.models import ActivityLog
from core.integrity import check_task_url_reservation_integrity
from projects.services import create_project
from tasks.models import Task, TaskStatus, TaskUrlReservation
from tasks.services import add_checklist_item, create_task, delete_task
from tasks.url_identity import is_task_url_reserved, task_url_digest
from workspaces.services import create_workspace, delete_workspace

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


def _create_project(workspace, actor):
    return create_project(
        workspace=workspace, name="Route project", description="", created_by=actor
    )


class TaskUrlIdentityReleaseTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="route-owner", is_staff=True)
        self.workspace = create_workspace(owner=self.owner, name="Route workspace")
        self.project = _create_project(self.workspace, self.owner)
        self.api = APIClient()
        self.api.force_authenticate(self.owner)
        self.client.force_login(self.owner)

    def route_kwargs(self, slug):
        return {
            "workspace_slug": self.workspace.slug,
            "project_slug": self.project.slug,
            "task_slug": slug,
        }

    def test_retired_url_rejects_all_stale_task_slug_writes(self):
        old = _create_task(self.project, self.owner, "Reusable title")
        old_id = old.pk
        old_item = add_checklist_item(task=old, text="Old step", actor=self.owner)
        old_route = self.route_kwargs(old.slug)
        old_url = reverse("api-task-detail", kwargs=old_route)
        self.assertEqual(self.api.delete(old_url).status_code, 204)
        self.assertFalse(Task.objects.filter(pk=old_id).exists())
        self.assertTrue(is_task_url_reserved(project=self.project, slug=old.slug))

        new_response = self.api.post(
            reverse("api-task-list"),
            {
                "workspace_slug": self.workspace.slug,
                "project_slug": self.project.slug,
                "title": "Reusable title",
                "description": "",
                "priority": "medium",
            },
            format="json",
        )
        self.assertEqual(new_response.status_code, 201, new_response.data)
        new = Task.objects.get(project=self.project, title="Reusable title")
        self.assertNotEqual(new.slug, old.slug)
        self.assertNotEqual(new.pk, old_id)
        self.assertTrue(is_task_url_reserved(project=self.project, slug=new.slug))
        new_item = add_checklist_item(task=new, text="Keep new step", actor=self.owner)
        before_logs = ActivityLog.objects.count()

        # Direct URL mutations all resolve the exact old slug, not the title.
        stale_api = [
            ("patch", "api-task-detail", {}, {"title": "Wrong title"}),
            ("delete", "api-task-detail", {}, {}),
            ("post", "api-task-archive", {}, {}),
            ("post", "api-task-restore", {}, {}),
            ("post", "api-task-checklist", {}, {"text": "Wrong step"}),
            (
                "patch", "api-task-checklist-detail", {"item_id": old_item.pk},
                {"text": "Wrong item"},
            ),
            ("delete", "api-task-checklist-detail", {"item_id": old_item.pk}, {}),
            ("post", "api-task-checklist-toggle", {"item_id": old_item.pk}, {}),
            ("post", "api-task-checklist-reorder", {}, {"item_ids": [new_item.pk]}),
        ]
        for method, name, extra, payload in stale_api:
            with self.subTest(method=method, endpoint=name):
                response = getattr(self.api, method)(
                    reverse(name, kwargs={**old_route, **extra}), payload, format="json"
                )
                self.assertEqual(response.status_code, 404, response.data)

        # These APIs take task slugs in the request body rather than the URL.
        bulk = self.api.post(
            reverse("api-task-bulk-update"),
            {
                "workspace_slug": self.workspace.slug,
                "project_slug": self.project.slug,
                "task_slugs": [old.slug, new.slug],
                "status": "done",
            },
            format="json",
        )
        self.assertEqual(bulk.status_code, 400, bulk.data)
        comment = self.api.post(
            reverse("api-comment-list"),
            {**old_route, "raw_text": "Wrong note"},
            format="json",
        )
        self.assertEqual(comment.status_code, 400, comment.data)

        for name, payload in (
            ("task-edit", {"title": "Wrong title", "status": "done"}),
            ("task-status-update", {"status": "done", "task_id": old_id}),
            ("comment-create", {"text": "Wrong note"}),
        ):
            with self.subTest(html=name):
                response = self.client.post(
                    reverse(name, kwargs=old_route), payload, headers={"HX-Request": "true"}
                )
                self.assertEqual(response.status_code, 404)
        self.assertEqual(self.api.get(old_url).status_code, 404)

        new.refresh_from_db()
        new_item.refresh_from_db()
        self.assertEqual(new.title, "Reusable title")
        self.assertEqual(new.status, TaskStatus.TODO)
        self.assertFalse(new.is_archived)
        self.assertEqual(new.checklist_items.count(), 1)
        self.assertEqual(new_item.text, "Keep new step")
        self.assertFalse(new_item.is_completed)
        self.assertFalse(new.comments.exists())
        self.assertEqual(ActivityLog.objects.count(), before_logs)
        self.assertEqual(
            self.api.get(reverse("api-task-detail", kwargs=self.route_kwargs(new.slug)))
            .status_code,
            200,
        )

    def test_route_claims_survive_project_and_workspace_recreation(self):
        first = _create_task(self.project, self.owner, "Fixed route")
        original_route = self.route_kwargs(first.slug)
        original_url = reverse("api-task-detail", kwargs=original_route)
        first_digest = task_url_digest(project=self.project, slug=first.slug)

        self.project.delete()
        self.project = _create_project(self.workspace, self.owner)
        self.assertEqual(self.project.slug, original_route["project_slug"])
        second = _create_task(self.project, self.owner, "Fixed route")
        self.assertNotEqual(second.slug, first.slug)
        second_route = self.route_kwargs(second.slug)
        second_digest = task_url_digest(project=self.project, slug=second.slug)

        delete_workspace(workspace=self.workspace, actor=self.owner)
        self.workspace = create_workspace(owner=self.owner, name="Route workspace")
        self.project = _create_project(self.workspace, self.owner)
        self.assertEqual(self.workspace.slug, original_route["workspace_slug"])
        self.assertEqual(self.project.slug, original_route["project_slug"])
        third = _create_task(self.project, self.owner, "Fixed route")
        self.assertNotIn(third.slug, [first.slug, second.slug])
        self.assertTrue(
            TaskUrlReservation.objects.filter(url_digest__in=[first_digest, second_digest])
            .count() == 2
        )
        self.assertEqual(self.api.delete(original_url).status_code, 404)
        self.assertEqual(
            self.api.patch(reverse("api-task-detail", kwargs=second_route),
                           {"title": "Wrong"}, format="json").status_code,
            404,
        )
        third.refresh_from_db()
        self.assertEqual(third.title, "Fixed route")

    def test_claim_scope_distinguishes_different_full_routes(self):
        other = create_project(
            workspace=self.workspace, name="Other project", description="", created_by=self.owner
        )
        first = _create_task(self.project, self.owner, "Same title")
        second = _create_task(other, self.owner, "Same title")
        self.assertEqual(first.slug, second.slug)
        self.assertNotEqual(
            task_url_digest(project=first.project, slug=first.slug),
            task_url_digest(project=second.project, slug=second.slug),
        )

    def test_delete_legacy_task_with_missing_claim_reserves_its_address(self):
        # Simulate a row inserted by an older writer after the data migration.
        legacy = Task.objects.create(
            project=self.project, title="Legacy task", slug="legacy-task", created_by=self.owner
        )
        self.assertFalse(is_task_url_reserved(project=self.project, slug=legacy.slug))
        self.assertEqual(
            check_task_url_reservation_integrity(),
            [f"Task {legacy.pk} has no reserved URL identity."],
        )
        old_slug = legacy.slug
        delete_task(task=legacy, actor=self.owner)
        self.assertTrue(is_task_url_reserved(project=self.project, slug=old_slug))
        fresh = _create_task(self.project, self.owner, "Legacy task")
        self.assertNotEqual(fresh.slug, old_slug)
        self.assertEqual(check_task_url_reservation_integrity(), [])

    def test_failed_creation_does_not_consume_a_url_claim(self):
        with patch("tasks.services.log_activity", side_effect=RuntimeError("Audit unavailable")):
            with self.assertRaises(RuntimeError):
                _create_task(self.project, self.owner, "Try again")
        self.assertFalse(is_task_url_reserved(project=self.project, slug="try-again"))
        self.assertFalse(Task.objects.filter(project=self.project, slug="try-again").exists())
        recreated = _create_task(self.project, self.owner, "Try again")
        self.assertEqual(recreated.slug, "try-again")

    def test_long_reservation_history_is_queried_in_batches(self):
        # Mix retired reservations with a live legacy row lacking a reservation.
        # The latter must still be rejected by the slug uniqueness scan.
        reserved = ["repeat"] + [f"repeat-{i}" for i in range(2, 102) if i != 33]
        TaskUrlReservation.objects.bulk_create([
            TaskUrlReservation(url_digest=task_url_digest(project=self.project, slug=slug))
            for slug in reserved
        ])
        Task.objects.create(
            project=self.project, title="Legacy", slug="repeat-33", created_by=self.owner
        )
        with CaptureQueriesContext(connection) as queries:
            fresh = _create_task(self.project, self.owner, "Repeat")
        self.assertEqual(fresh.slug, "repeat-102")
        self.assertTrue(is_task_url_reserved(project=self.project, slug=fresh.slug))
        reservation_selects = [
            q["sql"] for q in queries.captured_queries
            if q["sql"].startswith("SELECT") and '"tasks_taskurlreservation"' in q["sql"]
        ]
        # First candidate plus four 32-suffix windows, not 101 individual reads.
        self.assertEqual(len(reservation_selects), 5)

    def test_claim_suffix_respects_long_slug_field_limit(self):
        first = _create_task(self.project, self.owner, "a" * 255)
        delete_task(task=first, actor=self.owner)
        next_task = _create_task(self.project, self.owner, "a" * 255)
        self.assertEqual(len(next_task.slug), 255)
        self.assertTrue(next_task.slug.endswith("-2"))

    def test_project_admin_cannot_readdress_existing_task_urls(self):
        superuser = User.objects.create_superuser(username="route-admin", password="test-pass-123")
        self.client.force_login(superuser)
        other = create_workspace(owner=superuser, name="Other workspace")
        task = _create_task(self.project, self.owner, "Existing")
        url = reverse("admin:projects_project_change", args=[self.project.pk])
        response = self.client.get(url)
        form = response.context["adminform"].form
        self.assertNotIn("slug", form.fields)
        self.assertNotIn("workspace", form.fields)
        response = self.client.post(
            url,
            {
                "workspace": other.pk,
                "slug": "crafted-slug",
                "name": self.project.name,
                "description": self.project.description,
                "created_by": self.owner.pk,
                "_save": "Save",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.project.refresh_from_db()
        self.assertEqual(self.project.workspace_id, self.workspace.pk)
        self.assertEqual(self.project.slug, "route-project")
        self.assertTrue(is_task_url_reserved(project=self.project, slug=task.slug))


class TaskUrlConcurrentCreationTests(TransactionTestCase):
    def test_concurrent_same_title_creates_distinct_reserved_routes(self):
        if connection.vendor != "postgresql":
            self.skipTest("Requires PostgreSQL row-level locking.")
        owner = User.objects.create_user(username="concurrent-route-owner")
        workspace = create_workspace(owner=owner, name="Concurrent workspace")
        project = _create_project(workspace, owner)
        barrier = Barrier(2)

        def create_same_title():
            try:
                barrier.wait(timeout=10)
                task = _create_task(project, owner, "Concurrent task")
                return task.pk, task.slug
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            a = executor.submit(create_same_title)
            b = executor.submit(create_same_title)
            first, second = a.result(timeout=15), b.result(timeout=15)

        self.assertNotEqual(first[0], second[0])
        self.assertEqual({first[1], second[1]}, {"concurrent-task", "concurrent-task-2"})
        self.assertEqual(Task.objects.filter(project=project).count(), 2)
        for slug in (first[1], second[1]):
            self.assertTrue(is_task_url_reserved(project=project, slug=slug))
