from contextlib import contextmanager

from django.db import OperationalError, connection, transaction
from django.utils import timezone

from core.exceptions import DomainError
from core.permissions import (
    can_delete_workspace,
    can_manage_invitations,
    can_manage_membership,
    can_transfer_workspace_ownership,
    has_membership_role,
    is_invitation_recipient,
)
from core.slugs import create_with_unique_slug
from projects.models import Project
from projects.services import lock_projects_for_cascade
from tasks.models import Task
from workspaces.models import Invitation, Membership, MembershipRole, Workspace


@transaction.atomic
def create_workspace(*, owner, name: str) -> Workspace:
    workspace = create_with_unique_slug(
        model=Workspace,
        value=name,
        create_kwargs={"name": name, "owner": owner},
    )
    Membership.objects.create(workspace=workspace, user=owner, role=MembershipRole.OWNER)
    return workspace


@contextmanager
def _invitation_write():
    try:
        with transaction.atomic():
            yield
    except OperationalError as exc:
        # SQLite has no row locks: competing read-to-write upgrades may fail
        # immediately, even with a busy timeout. Roll back before reporting a
        # retry, without masking other database errors or retrying partial work.
        if connection.vendor == "sqlite":
            import sqlite3

            code = getattr(exc.__cause__, "sqlite_errorcode", None)
            if code is not None and (code & 0xFF) in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                raise DomainError(
                    "Another change is in progress. Please retry the invitation."
                ) from exc
        raise


@_invitation_write()
def create_invitation(*, workspace: Workspace, email: str, role: str, invited_by) -> Invitation:
    workspace = Workspace.objects.select_for_update(no_key=True).get(pk=workspace.pk)
    if not can_manage_invitations(workspace=workspace, user=invited_by):
        raise DomainError("Invitation creation requires admin access.")

    if role == MembershipRole.OWNER:
        raise DomainError("Invitations cannot grant the owner role.")

    normalized_email = email.strip().lower()

    if Membership.objects.filter(
        workspace=workspace,
        user__email__iexact=normalized_email,
    ).exists():
        raise DomainError("User is already a member of this workspace.")

    now = timezone.now()
    previous = Invitation.objects.filter(workspace=workspace, email__iexact=normalized_email)
    if previous.active(at=now).exists():
        raise DomainError("An active invitation already exists for this email.")

    # Retain expired tokens and accepted history; only the new token is redeemable.
    previous.filter(accepted_at__isnull=True, superseded_at__isnull=True).update(superseded_at=now)
    return Invitation.objects.create(
        workspace=workspace,
        email=normalized_email,
        role=role,
        invited_by=invited_by,
    )


def _lock_invitation(invitation: Invitation) -> Invitation:
    # Serialize creation, acceptance and revocation in one workspace; do not
    # trust a selector's copy of the token state after waiting for the lock.
    try:
        Workspace.objects.select_for_update(no_key=True).get(pk=invitation.workspace_id)
        return Invitation.objects.select_for_update().get(pk=invitation.pk)
    except (Workspace.DoesNotExist, Invitation.DoesNotExist) as exc:
        raise DomainError("Invitation no longer exists.") from exc


@_invitation_write()
def accept_invitation(*, invitation: Invitation, user) -> Membership:
    invitation = _lock_invitation(invitation)
    user_email = getattr(user, "email", "").strip().lower()
    if not user_email:
        raise DomainError("A verified email is required to accept this invitation.")

    if not is_invitation_recipient(invitation=invitation, user=user):
        raise DomainError("This invitation is intended for a different email address.")

    if invitation.accepted_at is not None:
        raise DomainError("Invitation has already been accepted.")

    now = timezone.now()
    if invitation.superseded_at is not None or invitation.expires_at <= now:
        raise DomainError("Invitation has expired.")

    if Membership.objects.filter(workspace=invitation.workspace, user=user).exists():
        raise DomainError("User is already a member of this workspace.")

    membership = Membership.objects.create(
        workspace=invitation.workspace,
        user=user,
        role=invitation.role,
    )
    invitation.accepted_at = now
    invitation.save(update_fields=["accepted_at"])
    return membership


@_invitation_write()
def revoke_invitation(*, invitation: Invitation, actor) -> None:
    invitation = _lock_invitation(invitation)
    if not can_manage_invitations(workspace=invitation.workspace, user=actor):
        raise DomainError("Invitation revocation requires admin access.")

    if invitation.accepted_at is not None:
        raise DomainError("Accepted invitations cannot be revoked.")

    invitation.delete()


@transaction.atomic
def change_membership_role(*, membership: Membership, role: str, actor) -> Membership:
    if not can_manage_membership(membership=membership, user=actor):
        raise DomainError("Membership role changes require elevated access.")

    if membership.role == MembershipRole.OWNER:
        raise DomainError("Owner membership cannot be changed.")

    if role == MembershipRole.OWNER:
        raise DomainError("Owner role can only be assigned during workspace creation.")

    membership.role = role
    membership.save(update_fields=["role"])
    return membership


@transaction.atomic
def transfer_workspace_ownership(
    *,
    workspace: Workspace,
    new_owner_membership: Membership,
    actor,
) -> Workspace:
    if not can_transfer_workspace_ownership(workspace=workspace, user=actor):
        raise DomainError("Ownership transfer requires the current workspace owner.")

    if new_owner_membership.workspace_id != workspace.id:
        raise DomainError("New owner must already be a member of this workspace.")

    current_owner_membership = Membership.objects.get(
        workspace=workspace,
        user=workspace.owner,
        role=MembershipRole.OWNER,
    )
    if new_owner_membership.id == current_owner_membership.id:
        return workspace

    current_owner_membership.role = MembershipRole.ADMIN
    current_owner_membership.save(update_fields=["role"])

    new_owner_membership.role = MembershipRole.OWNER
    new_owner_membership.save(update_fields=["role"])

    workspace.owner = new_owner_membership.user
    workspace.save(update_fields=["owner", "updated_at"])
    return workspace


@transaction.atomic
def remove_membership(*, membership: Membership, actor) -> None:
    membership = _lock_membership(membership)
    if not can_manage_membership(membership=membership, user=actor):
        raise DomainError("Membership removal requires elevated access.")
    _delete_unassigned_membership(membership)


def _lock_membership(membership: Membership) -> Membership:
    try:
        return Membership.objects.select_for_update().get(pk=membership.pk)
    except Membership.DoesNotExist as exc:
        raise DomainError("Membership no longer exists.") from exc


@transaction.atomic
def remove_membership_from_admin(*, membership: Membership) -> None:
    """The ModelAdmin checks Django delete permission; enforce the same data invariants."""
    _delete_unassigned_membership(_lock_membership(membership))


def _delete_unassigned_membership(membership: Membership) -> None:
    if membership.role == MembershipRole.OWNER:
        raise DomainError("Owner membership cannot be removed.")

    # Task writers lock this membership when assigning. Do not lock tasks here:
    # writers already hold project/task locks, and this read must not invert them.
    assigned = list(
        Task.objects.filter(
            project__workspace_id=membership.workspace_id, assignee_id=membership.user_id
        )
        .order_by("pk")
        .values_list("pk", "title")[:6]
    )
    if assigned:
        examples = ", ".join(f"#{pk} {title}" for pk, title in assigned[:5])
        if len(assigned) > 5:
            examples += ", …"
        raise DomainError(
            f"Reassign or unassign these tasks before removing this member: {examples}."
        )
    membership.delete()


@transaction.atomic
def delete_workspace(*, workspace: Workspace, actor) -> None:
    if not can_delete_workspace(workspace=workspace, user=actor):
        raise DomainError("Workspace deletion requires the current workspace owner.")

    lock_projects_for_cascade(Project.objects.filter(workspace_id=workspace.pk))
    workspace.delete()


def ensure_workspace_access(*, membership: Membership | None) -> Membership:
    if membership is None:
        raise DomainError("Workspace access denied.")
    return membership


def ensure_workspace_admin(*, membership: Membership | None) -> Membership:
    if not has_membership_role(membership, MembershipRole.OWNER, MembershipRole.ADMIN):
        raise DomainError("Admin access required.")
    return membership
