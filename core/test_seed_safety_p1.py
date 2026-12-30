from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from core.models import DemoSeedState
from core.seed import DEMO_USER_SPECS, DEMO_WORKSPACE_SLUG, seed_demo_data
from projects.services import create_project
from workspaces.models import Invitation, Membership, MembershipRole, Workspace
from workspaces.services import create_invitation, create_workspace, transfer_workspace_ownership


class DemoSeedSafetyTests(TestCase):
    def setUp(self):
        self.User = get_user_model()
        self.normal_owner = self.User.objects.create_user(
            username="ordinary-owner",
            email="ordinary@example.invalid",
            password="ordinary-password",
        )

    def run_seed(self, *, reset=False):
        call_command(
            "seed_demo_data",
            password="fixture-seed-password",
            reset=reset,
            stdout=StringIO(),
            stderr=StringIO(),
        )

    def test_unmarked_workspace_collision_rejects_refresh_and_reset_without_deletion(self):
        workspace = create_workspace(owner=self.normal_owner, name=DEMO_WORKSPACE_SLUG)
        project = create_project(
            workspace=workspace, name="Owner work", description="", created_by=self.normal_owner
        )
        for reset in [False, True]:
            with self.subTest(reset=reset):
                with self.assertRaises(CommandError):
                    self.run_seed(reset=reset)
                workspace.refresh_from_db()
                self.assertEqual(workspace.owner_id, self.normal_owner.pk)
                self.assertTrue(type(project).objects.filter(pk=project.pk).exists())
                self.assertFalse(self.User.objects.filter(username=DEMO_USER_SPECS[0][0]).exists())

    def test_reserved_login_or_email_collision_preserves_ordinary_account(self):
        for field in ["username", "email"]:
            with self.subTest(field=field):
                values = {"username": "different", "email": "different@example.invalid"}
                values[field] = DEMO_USER_SPECS[1][0 if field == "username" else 1]
                other = self.User.objects.create_user(**values, password="original-password")
                for reset in [False, True]:
                    with self.assertRaises(CommandError):
                        self.run_seed(reset=reset)
                    other.refresh_from_db()
                    self.assertTrue(other.check_password("original-password"))
                    self.assertEqual(other.email, values["email"])
                    self.assertFalse(Workspace.objects.filter(slug=DEMO_WORKSPACE_SLUG).exists())
                other.delete()

    def test_fresh_demo_identity_conflicts_with_external_invitation_history(self):
        ordinary = create_workspace(owner=self.normal_owner, name="Ordinary organization")
        email = DEMO_USER_SPECS[2][1]
        invitation = create_invitation(
            workspace=ordinary,
            email=email,
            role=MembershipRole.MEMBER,
            invited_by=self.normal_owner,
        )
        for accepted_at, expires_at in [
            (None, timezone.now() + timezone.timedelta(days=1)),
            (None, timezone.now() - timezone.timedelta(days=1)),
            (
                timezone.now() - timezone.timedelta(days=2),
                timezone.now() - timezone.timedelta(days=1),
            ),
        ]:
            # Exercise case-insensitive lookup against retained invitation data.
            Invitation.objects.filter(pk=invitation.pk).update(
                email=email.upper(),
                accepted_at=accepted_at,
                expires_at=expires_at,
            )
            for reset in [False, True]:
                with self.subTest(accepted_at=accepted_at, expires_at=expires_at, reset=reset):
                    with self.assertRaises(CommandError):
                        self.run_seed(reset=reset)
                    self.assertFalse(self.User.objects.filter(email__iexact=email).exists())
                    self.assertFalse(Workspace.objects.filter(slug=DEMO_WORKSPACE_SLUG).exists())
                    invitation.refresh_from_db()
                    self.assertEqual(invitation.email, email.upper())
                    self.assertEqual(invitation.accepted_at, accepted_at)
                    self.assertEqual(invitation.expires_at, expires_at)

    def test_registered_fixture_cannot_change_user_participating_in_ordinary_workspace(self):
        self.run_seed()
        demo_actor = self.User.objects.get(username=DEMO_USER_SPECS[1][0])
        ordinary = create_workspace(owner=self.normal_owner, name="Ordinary organization")
        member = Membership.objects.create(
            workspace=ordinary, user=demo_actor, role=MembershipRole.MEMBER
        )
        original_hash = demo_actor.password
        for reset in [False, True]:
            with self.subTest(reset=reset):
                with self.assertRaises(CommandError):
                    self.run_seed(reset=reset)
                demo_actor.refresh_from_db()
                self.assertEqual(demo_actor.password, original_hash)
                self.assertTrue(Membership.objects.filter(pk=member.pk).exists())

    def test_failure_after_seed_work_rolls_back_original_fixture(self):
        self.run_seed()
        fixture = Workspace.objects.get(slug=DEMO_WORKSPACE_SLUG)
        users = list(self.User.objects.filter(username__in=[name for name, _ in DEMO_USER_SPECS]))
        initial_user_ids = [user.pk for user in users]
        with patch("core.seed.ensure_demo_invitation", side_effect=ValueError("test rollback")):
            with self.assertRaises(CommandError):
                self.run_seed(reset=True)
        self.assertTrue(Workspace.objects.filter(pk=fixture.pk).exists())
        self.assertEqual(self.User.objects.filter(pk__in=initial_user_ids).count(), len(users))
        self.run_seed()

    def test_marked_fixture_still_refreshes_and_resets_without_touching_other_workspace(self):
        ordinary = create_workspace(owner=self.normal_owner, name="Ordinary")
        first = seed_demo_data(password="test-seed-pass")
        second = seed_demo_data(password="test-seed-pass")
        self.assertEqual(first["workspace"], 1)
        self.assertEqual(second["workspace"], 0)
        third = seed_demo_data(password="test-seed-pass", reset=True)
        self.assertEqual(third["reset"], 1)
        self.assertTrue(Workspace.objects.filter(pk=ordinary.pk).exists())

    def test_registered_fixture_transferred_to_real_owner_is_never_reclaimed(self):
        self.run_seed()
        fixture = Workspace.objects.get(slug=DEMO_WORKSPACE_SLUG)
        new_owner = Membership.objects.create(
            workspace=fixture,
            user=self.normal_owner,
            role=MembershipRole.MEMBER,
        )
        transfer_workspace_ownership(
            workspace=fixture,
            new_owner_membership=new_owner,
            actor=fixture.owner,
        )
        for reset in [False, True]:
            with self.subTest(reset=reset):
                with self.assertRaises(CommandError):
                    self.run_seed(reset=reset)
                fixture.refresh_from_db()
                self.assertEqual(fixture.owner_id, self.normal_owner.pk)

    def test_legacy_named_rows_not_auto_adopted(self):
        self.run_seed()
        registered = DemoSeedState.objects.get(pk=1)
        workspace_id = registered.workspace_id
        registered.delete()
        for reset in [False, True]:
            with self.assertRaises(CommandError):
                self.run_seed(reset=reset)
            self.assertTrue(Workspace.objects.filter(pk=workspace_id).exists())
        self.assertFalse(DemoSeedState.objects.exists())


class DemoSeedProvenanceMigrationTests(TransactionTestCase):
    def test_migration_does_not_infer_legacy_identity(self):
        user_model = get_user_model()
        owner = user_model.objects.create_user(
            username=DEMO_USER_SPECS[0][0], email="real@example.invalid"
        )
        workspace = create_workspace(owner=owner, name=DEMO_WORKSPACE_SLUG)
        executor = MigrationExecutor(connection)
        executor.migrate([("core", None)])
        try:
            executor = MigrationExecutor(connection)
            executor.migrate([("core", "0001_initial")])
            self.assertFalse(DemoSeedState.objects.exists())
            with self.assertRaises(CommandError):
                call_command("seed_demo_data", reset=True, stdout=StringIO(), stderr=StringIO())
            workspace.refresh_from_db()
            owner.refresh_from_db()
            self.assertEqual(workspace.owner_id, owner.pk)
            self.assertEqual(owner.email, "real@example.invalid")
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())
