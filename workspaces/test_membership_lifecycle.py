from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Barrier, local
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import close_old_connections, connection, connections, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone

from comments.services import add_comment
from core import agent
from core.exceptions import DomainError
from projects.services import create_project
from tasks.models import Task, TaskPriority
from tasks.services import assign_task, create_task
from workspaces.models import Invitation, Membership, MembershipRole
from workspaces.services import (
    accept_invitation,
    create_invitation,
    create_workspace,
    remove_membership,
)

User = get_user_model()


class MembershipLifecycleTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", email="owner@example.com")
        self.user = User.objects.create_user("staffer", email="staffer@example.com")
        self.workspace = create_workspace(owner=self.owner, name="Office")
        self.invites_url = f"/api/workspaces/{self.workspace.slug}/invitations/"
        self.members_url = f"/workspaces/{self.workspace.slug}/members/"
        self.payload = {"email": self.user.email, "role": MembershipRole.ADMIN}

    def invite(self):
        return create_invitation(workspace=self.workspace, invited_by=self.owner, **self.payload)

    def test_http_removal_reinvite_with_historical_authorship_and_single_use_tokens(self):
        self.client.force_login(self.owner)
        created = self.client.post(self.invites_url, self.payload)
        self.assertEqual(created.status_code, 201)
        first = created.json()["token"]
        self.assertEqual(self.client.post(self.invites_url, self.payload).status_code, 400)
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(f"/api/invitations/{first}/accept/").status_code, 201)
        member = Membership.objects.get(workspace=self.workspace, user=self.user)

        project = create_project(
            workspace=self.workspace, created_by=self.user, name="Old project", description=""
        )
        task = create_task(
            project=project,
            created_by=self.user,
            assignee=self.user,
            title="Handover",
            description="",
            priority=TaskPriority.HIGH,
            due_date=None,
        )
        comment = add_comment(task=task, author=self.user, text="Remember this")
        self.client.force_login(self.owner)
        url = f"/api/workspaces/{self.workspace.slug}/memberships/{member.pk}/"
        rejected = self.client.delete(url)
        self.assertEqual(rejected.status_code, 400)
        self.assertIn(f"#{task.pk} Handover", rejected.json()["detail"])
        self.assertTrue(Membership.objects.filter(pk=member.pk).exists())
        assign_task(task=task, assignee=None, actor=self.owner)
        self.assertEqual(self.client.delete(url).status_code, 204)
        call_command("check_domain_integrity", stdout=StringIO())
        for obj, attr in [
            (project, "created_by_id"),
            (task, "created_by_id"),
            (comment, "author_id"),
        ]:
            obj.refresh_from_db()
            self.assertEqual(getattr(obj, attr), self.user.pk)

        # The former member cannot regain access by presenting their old token.
        self.client.force_login(self.user)
        self.assertEqual(
            self.client.get(f"/api/workspaces/{self.workspace.slug}/").status_code, 404
        )
        self.assertEqual(self.client.post(f"/api/invitations/{first}/accept/").status_code, 400)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(self.members_url, self.payload).status_code, 302)
        second = Invitation.objects.active().get(workspace=self.workspace, email=self.user.email)
        self.assertNotEqual(str(second.token), first)
        listing = self.client.get(self.members_url)
        self.assertContains(listing, str(second.token))
        self.assertNotContains(listing, first)
        self.assertEqual(self.client.post(self.invites_url, self.payload).status_code, 400)
        self.client.force_login(self.user)
        self.assertEqual(
            self.client.post(f"/api/invitations/{second.token}/accept/").status_code, 201
        )
        self.assertEqual(
            self.client.get(f"/api/workspaces/{self.workspace.slug}/").status_code, 200
        )
        self.assertEqual(Invitation.objects.filter(accepted_at__isnull=False).count(), 2)
        call_command("check_domain_integrity", stdout=StringIO())

    def test_expired_invite_is_retained_and_stale_instances_cannot_be_redeemed(self):
        first = self.invite()
        Invitation.objects.filter(pk=first.pk).update(expires_at=timezone.now())
        second = self.invite()
        with self.assertRaises(DomainError):
            accept_invitation(invitation=first, user=self.user)
        first.refresh_from_db()
        self.assertEqual(first.state, "superseded")
        accept_invitation(invitation=second, user=self.user)
        with self.assertRaisesMessage(DomainError, "already been accepted"):
            accept_invitation(invitation=second, user=self.user)

    def test_admin_cannot_bypass_assignment_guard_on_archived_or_live_tasks(self):
        self.owner.is_staff = self.owner.is_superuser = True
        self.owner.save(update_fields=["is_staff", "is_superuser"])
        member = accept_invitation(invitation=self.invite(), user=self.user)
        project = create_project(
            workspace=self.workspace, created_by=self.owner, name="History", description=""
        )
        task = create_task(
            project=project,
            created_by=self.owner,
            assignee=self.user,
            title="Archived",
            description="",
            priority=TaskPriority.MEDIUM,
            due_date=None,
        )
        task.is_archived = True
        task.save(update_fields=["is_archived"])
        self.client.force_login(self.owner)
        response = self.client.post(
            f"/admin/workspaces/membership/{member.pk}/delete/", {"post": "yes"}
        )
        self.assertContains(response, f"#{task.pk} Archived", status_code=400)
        self.assertTrue(Membership.objects.filter(pk=member.pk).exists())


@skipUnlessDBFeature("has_select_for_update")
class ConcurrentMembershipTests(TransactionTestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner")
        self.person = User.objects.create_user("person", email="person@example.com")
        self.workspace = create_workspace(owner=self.owner, name="Shop")

    def race(self, *actions):
        barrier = Barrier(len(actions))

        def run(action):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                action()
                return "ok"
            except DomainError:
                return "rejected"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(actions)) as pool:
            return sorted(pool.map(run, actions))

    def test_only_one_concurrent_invite_and_one_acceptance(self):
        def invite():
            create_invitation(
                workspace=self.workspace,
                email=self.person.email,
                invited_by=self.owner,
                role=MembershipRole.MEMBER,
            )

        self.assertEqual(self.race(invite, invite), ["ok", "rejected"])
        inv = Invitation.objects.get()

        def accept():
            accept_invitation(invitation=inv, user=self.person)

        self.assertEqual(self.race(accept, accept), ["ok", "rejected"])

    def test_assignment_and_removal_cannot_commit_an_orphan(self):
        member = Membership.objects.create(
            workspace=self.workspace, user=self.person, role=MembershipRole.MEMBER
        )
        project = create_project(
            workspace=self.workspace, created_by=self.owner, name="Concurrent", description=""
        )
        task = create_task(
            project=project,
            created_by=self.owner,
            assignee=None,
            title="Scheduled",
            description="",
            priority=TaskPriority.LOW,
            due_date=None,
        )
        self.assertEqual(
            self.race(
                lambda: assign_task(task=task, assignee=self.person, actor=self.owner),
                lambda: remove_membership(membership=member, actor=self.owner),
            ),
            ["ok", "rejected"],
        )
        task.refresh_from_db()
        self.assertEqual(
            task.assignee_id == self.person.pk, Membership.objects.filter(user=self.person).exists()
        )

    @skipUnless(connection.vendor == "postgresql", "requires PostgreSQL row lock modes")
    def test_batch_assignments_in_different_projects_share_membership_locks(self):
        members = [self.person, User.objects.create_user("other")]
        projects = [
            create_project(
                workspace=self.workspace, created_by=self.owner, name=name, description=""
            )
            for name in ("North", "South")
        ]
        for person in members:
            Membership.objects.create(
                workspace=self.workspace, user=person, role=MembershipRole.MEMBER
            )

        after_first_block = Barrier(2)
        progress = local()
        execute = agent._execute_parsed_request

        def synchronize_first_writes(*args, **kwargs):
            result = execute(*args, **kwargs)
            if not getattr(progress, "first_done", False):
                progress.first_done = True
                after_first_block.wait(timeout=10)
            return result

        def batch(i):
            blocks = [
                f"action: create_task\nworkspace: id:{self.workspace.pk}"
                f"\nproject: id:{projects[i].pk}"
                f"\ntitle: Task {i}-{step}\nassignee: id:{members[(i + step) % 2].pk}"
                for step in (0, 1)
            ]
            agent.execute_agent_batch_request(
                actor_ref=self.owner.username, request_text="\n---\n".join(blocks)
            )

        # Wait after real writes inside each transaction; only their member lock order differs.
        with patch.object(agent, "_execute_parsed_request", side_effect=synchronize_first_writes):
            self.assertEqual(self.race(lambda: batch(0), lambda: batch(1)), ["ok", "ok"])
        self.assertCountEqual(
            Task.objects.values_list("project_id", "assignee_id"),
            [(project.pk, member.pk) for project in projects for member in members],
        )


class InvitationMigrationTests(TransactionTestCase):
    def test_forward_preserves_token_and_unsafe_reverse_refuses_without_data_loss(self):
        old = [("workspaces", "0002_membership_workspaces__user_id_5e5274_idx")]
        latest = [("workspaces", "0003_preserve_invitation_history")]
        owner = User.objects.create_user("legacy")
        workspace = create_workspace(owner=owner, name="old")
        MigrationExecutor(connection).migrate(old)
        try:
            historical = MigrationExecutor(connection).loader.project_state(old).apps
            old_invite = historical.get_model("workspaces", "Invitation").objects.create(
                workspace_id=workspace.pk,
                invited_by_id=owner.pk,
                email="former@example.com",
                role="member",
                accepted_at=timezone.now(),
            )
            MigrationExecutor(connection).migrate(latest)
            self.assertEqual(Invitation.objects.get(pk=old_invite.pk).token, old_invite.token)
            new_invite = create_invitation(
                workspace=workspace, invited_by=owner, email=old_invite.email, role="member"
            )
            with self.assertRaisesMessage(IrreversibleError, "pre-migration backup"):
                MigrationExecutor(connection).migrate(old)
            self.assertEqual(
                set(Invitation.objects.values_list("token", flat=True)),
                {old_invite.token, new_invite.token},
            )
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())


@skipUnless(connection.vendor == "sqlite", "SQLite write-lock behavior")
class SqliteInvitationContentionTests(TransactionTestCase):
    def test_conflicting_writer_gets_retry_and_accepts_no_partial_work(self):
        owner = User.objects.create_user("sqlite-owner")
        workspace = create_workspace(owner=owner, name="SQLite")

        def invite(email):
            return create_invitation(
                workspace=workspace, email=email, invited_by=owner, role=MembershipRole.MEMBER
            )

        def second_writer():
            try:
                invite("second@example.com")
            finally:
                connections.close_all()

        # Hold a real write lock, then issue a separate ordinary invitation
        # through a different DB connection. Committing frees the retry.
        with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
            invite("first@example.com")
            with self.assertRaisesMessage(DomainError, "retry"):
                pool.submit(second_writer).result(timeout=10)
        self.assertFalse(Invitation.objects.filter(email="second@example.com").exists())
        self.assertEqual(invite("second@example.com").state, "pending")
