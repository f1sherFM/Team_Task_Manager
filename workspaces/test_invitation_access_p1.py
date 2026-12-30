from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from workspaces.models import Membership, MembershipRole
from workspaces.services import create_invitation, create_workspace


class InvitationDisclosureTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.owner = user_model.objects.create_user(
            username="fixture-owner", email="owner@example.invalid"
        )
        cls.admin = user_model.objects.create_user(
            username="fixture-admin", email="admin@example.invalid"
        )
        cls.member = user_model.objects.create_user(
            username="fixture-member", email="member@example.invalid"
        )
        cls.recipient = user_model.objects.create_user(
            username="fixture-recipient", email="recipient@example.invalid"
        )
        cls.outside = user_model.objects.create_user(
            username="fixture-outside", email="outside@example.invalid"
        )
        cls.workspace = create_workspace(owner=cls.owner, name="Fixture organization")
        Membership.objects.create(
            workspace=cls.workspace, user=cls.admin, role=MembershipRole.ADMIN
        )
        Membership.objects.create(
            workspace=cls.workspace, user=cls.member, role=MembershipRole.MEMBER
        )
        cls.invitation = create_invitation(
            workspace=cls.workspace,
            email=cls.recipient.email,
            role=MembershipRole.MEMBER,
            invited_by=cls.owner,
        )
        cls.managed = create_workspace(owner=cls.member, name="Separately managed")
        cls.managed_invite = create_invitation(
            workspace=cls.managed,
            email="managed@example.invalid",
            role=MembershipRole.MEMBER,
            invited_by=cls.member,
        )

    def invitation_url(self):
        return reverse("invitation-accept", args=[self.invitation.token])

    def test_role_matrix_on_members_page_and_rest_list(self):
        for actor, permitted in [(self.owner, True), (self.admin, True), (self.member, False)]:
            with self.subTest(role=actor.username):
                self.client.force_login(actor)
                url = reverse("workspace-members", args=[self.workspace.slug])
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                contents = response.content.decode()
                self.assertEqual(self.recipient.email in contents, permitted)
                self.assertEqual(self.invitation_url() in contents, permitted)
                self.assertEqual(str(self.invitation.token) in contents, permitted)
                if permitted:
                    self.assertContains(response, "Revoke invitation")
                else:
                    self.assertNotContains(response, "Revoke invitation")
                    self.assertEqual(list(response.context["invitations"]), [])
                    self.assertContains(response, self.member.username)

                api = APIClient()
                api.force_authenticate(actor)
                rest = api.get(reverse("api-workspace-invitations", args=[self.workspace.slug]))
                self.assertEqual(rest.status_code, 200 if permitted else 403)
                self.assertEqual(str(self.invitation.token) in rest.content.decode(), permitted)

    def test_dashboard_and_detail_only_include_managed_invitations(self):
        self.client.force_login(self.member)
        home = self.client.get(reverse("home"))
        self.assertNotContains(home, self.recipient.email)
        self.assertContains(home, self.managed_invite.email)

        detail = self.client.get(reverse("workspace-detail", args=[self.workspace.slug]))
        self.assertNotContains(detail, 'ttm-mini-stat-label">Invitations')
        self.assertContains(
            self.client.get(reverse("workspace-detail", args=[self.managed.slug])),
            'ttm-mini-stat-label">Invitations',
        )
        summary = self.client.get(reverse("ecosystem-summary")).json()
        self.assertIn({"label": "Open invites", "value": 1}, summary["metrics"])

        for actor in [self.owner, self.admin]:
            self.client.force_login(actor)
            self.assertContains(self.client.get(reverse("home")), self.recipient.email)
            summary = self.client.get(reverse("ecosystem-summary")).json()
            self.assertIn({"label": "Open invites", "value": 1}, summary["metrics"])

    def test_unrelated_users_cannot_view_invite_details(self):
        for actor in [self.member, self.outside]:
            with self.subTest(role=actor.username):
                self.client.force_login(actor)
                response = self.client.get(self.invitation_url())
                self.assertEqual(response.status_code, 404)
                self.assertNotIn(self.recipient.email, response.content.decode())
                self.assertNotIn(self.workspace.name, response.content.decode())
                self.assertEqual(self.client.post(self.invitation_url()).status_code, 404)

    def test_managers_and_recipient_can_view_then_recipient_accepts(self):
        for actor in [self.owner, self.admin, self.recipient]:
            self.client.force_login(actor)
            self.assertContains(self.client.get(self.invitation_url()), self.recipient.email)
        self.client.force_login(self.recipient)
        self.assertEqual(self.client.post(self.invitation_url()).status_code, 302)
        self.invitation.refresh_from_db()
        self.assertIsNotNone(self.invitation.accepted_at)
        self.assertTrue(
            Membership.objects.filter(workspace=self.workspace, user=self.recipient).exists()
        )

    def test_other_workspace_and_anonymous_boundaries(self):
        self.client.force_login(self.outside)
        self.assertEqual(
            self.client.get(reverse("workspace-members", args=[self.workspace.slug])).status_code,
            404,
        )
        api = APIClient()
        api.force_authenticate(self.outside)
        self.assertEqual(
            api.get(reverse("api-workspace-invitations", args=[self.workspace.slug])).status_code,
            404,
        )
        self.client.logout()
        self.assertEqual(self.client.get(self.invitation_url()).status_code, 302)
