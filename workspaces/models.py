import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone


class MembershipRole(models.TextChoices):
    OWNER = "owner", "Owner"
    ADMIN = "admin", "Admin"
    MEMBER = "member", "Member"


def default_invitation_expiry():
    return timezone.now() + timedelta(days=7)


class Workspace(models.Model):
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="owned_workspaces",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name",)

    def __str__(self) -> str:
        return self.name


class Membership(models.Model):
    workspace = models.ForeignKey(
        Workspace,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="workspace_memberships",
    )
    role = models.CharField(max_length=20, choices=MembershipRole.choices)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("workspace", "user"),
                name="unique_workspace_membership",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "workspace"]),
        ]
        ordering = ("workspace", "user")

    def __str__(self) -> str:
        return f"{self.user} @ {self.workspace} ({self.role})"


class InvitationQuerySet(models.QuerySet):
    def active(self, *, at=None):
        return self.filter(
            accepted_at__isnull=True,
            superseded_at__isnull=True,
            expires_at__gt=timezone.now() if at is None else at,
        )


class Invitation(models.Model):
    objects = InvitationQuerySet.as_manager()

    workspace = models.ForeignKey(
        Workspace,
        on_delete=models.CASCADE,
        related_name="invitations",
    )
    email = models.EmailField()
    role = models.CharField(max_length=20, choices=MembershipRole.choices)
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="sent_workspace_invitations",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(default=default_invitation_expiry)
    accepted_at = models.DateTimeField(blank=True, null=True)
    superseded_at = models.DateTimeField(blank=True, null=True, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("workspace", "email"),
                condition=models.Q(accepted_at__isnull=True, superseded_at__isnull=True),
                name="unique_workspace_pending_invitation",
            ),
        ]
        ordering = ("-created_at",)

    @property
    def state(self) -> str:
        if self.accepted_at is not None:
            return "accepted"
        if self.superseded_at is not None:
            return "superseded"
        return "pending" if self.expires_at > timezone.now() else "expired"

    def __str__(self) -> str:
        return f"{self.email} -> {self.workspace}"
