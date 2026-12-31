from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from projects.services import create_project
from tasks.models import TaskPriority
from tasks.services import archive_task, create_task
from workspaces.models import Invitation, Membership, MembershipRole
from workspaces.services import create_workspace


class DashboardScopeTests(TestCase):
    def test_home_and_summary_share_activity_expiry_and_membership_scope(self):
        User = get_user_model()
        owner = User.objects.create_user("scheduler")
        member = User.objects.create_user("colleague")
        outsider = User.objects.create_user("unrelated")
        workspace = create_workspace(owner=owner, name="Office")
        private = create_workspace(owner=outsider, name="Unrelated Book Club")
        Membership.objects.create(workspace=workspace, user=member, role=MembershipRole.MEMBER)
        project = create_project(workspace=workspace, name="Jobs", description="", created_by=owner)

        def new_task(title, days):
            return create_task(
                project=project,
                title=title,
                description="",
                created_by=owner,
                assignee=None,
                due_date=timezone.localdate() + timedelta(days=days),
                priority=TaskPriority.MEDIUM,
            )

        late = new_task("Past work", -1)
        soon = new_task("Tomorrow's delivery", 1)
        now = timezone.now()
        for email, seconds, ws in [
            ("expired", -1, workspace),
            ("boundary", 0, workspace),
            ("open", 1, workspace),
            ("private", 1, private),
        ]:
            Invitation.objects.create(
                workspace=ws,
                invited_by=ws.owner,
                email=f"{email}@example.com",
                role=MembershipRole.MEMBER,
                expires_at=now + timedelta(seconds=seconds),
            )
        self.client.force_login(owner)
        with patch("django.utils.timezone.now", return_value=now):
            for archived in [False, True]:
                with self.subTest(archived=archived):
                    if archived:
                        for task in (late, soon):
                            archive_task(task=task, actor=owner)
                    home = self.client.get("/")
                    summary = self.client.get("/ecosystem/summary/")
                    self.assertEqual(summary.status_code, 200)
                    metrics = {m["label"]: m["value"] for m in summary.json()["metrics"]}
                    self.assertEqual(metrics["Overdue tasks"], int(not archived))
                    self.assertEqual(
                        home.context["dashboard"]["overdue_task_count"], int(not archived)
                    )
                    self.assertContains(home, "2 members")
                    self.assertNotContains(home, private.name)
                    self.assertContains(home, "open@example.com")
                    self.assertNotContains(home, "boundary@example.com")
                    self.assertNotContains(home, "expired@example.com")
                    self.assertNotContains(home, "private@example.com")
                    self.assertEqual(metrics["Open invites"], 1)
                    self.assertEqual(
                        list(home.context["dashboard"]["due_soon_tasks"]),
                        [] if archived else [soon],
                    )
