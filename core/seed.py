from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from activity.models import ActivityLog
from comments.models import Comment
from comments.services import add_comment
from core.exceptions import DomainError
from core.logging_utils import context_extra, get_ttm_logger
from core.models import DemoSeedState
from projects.models import Project
from projects.services import archive_project, create_project
from tasks.models import Task, TaskPriority, TaskStatus
from tasks.services import create_task, update_task
from workspaces.models import Invitation, Membership, MembershipRole, Workspace
from workspaces.services import create_invitation, create_workspace, delete_workspace

logger = get_ttm_logger("seed")
User = get_user_model()

DEFAULT_DEMO_PASSWORD = "demo12345"
DEMO_USER_SPECS = (
    ("demo_ui", "demo_ui@example.com"),
    ("ops_admin", "ops_admin@example.com"),
    ("teammate", "teammate@example.com"),
)
DEMO_WORKSPACE_SLUG = "north-star-studio"
DEMO_STATE_FIELDS = ("owner_user", "admin_user", "member_user")


def _seed_conflict(message: str) -> DomainError:
    return DomainError(
        f"{message} No existing data was adopted as demo data. "
        "Use an isolated, empty demo database, or review the existing fixture and back it up."
    )


def _load_fixture(state: DemoSeedState) -> tuple[Workspace | None, dict]:
    """Lock provenance and its registered rows before doing any domain writes."""
    user_ids = [getattr(state, f"{field}_id") for field in DEMO_STATE_FIELDS]
    refs = [state.workspace_id, *user_ids]
    if all(ref is None for ref in refs):
        return None, {}
    if any(ref is None for ref in refs) or len(set(user_ids)) != len(user_ids):
        raise _seed_conflict("The registered demo fixture is incomplete.")

    workspace = Workspace.objects.select_for_update().filter(pk=state.workspace_id).first()
    locked_users = {
        user.pk: user
        for user in User.objects.select_for_update().filter(pk__in=user_ids).order_by("pk")
    }
    if workspace is None or len(locked_users) != len(user_ids):
        raise _seed_conflict("The registered demo fixture no longer exists.")
    users = {
        username: locked_users[user_id]
        for (username, _), user_id in zip(DEMO_USER_SPECS, user_ids, strict=True)
    }
    if workspace.slug != DEMO_WORKSPACE_SLUG or workspace.owner_id != users["demo_ui"].pk:
        raise _seed_conflict("The registered demo workspace has changed identity or owner.")
    return workspace, users


def _check_fixture_identity(workspace: Workspace | None, users: dict) -> None:
    matching_workspaces = Workspace.objects.filter(slug=DEMO_WORKSPACE_SLUG)
    if workspace is not None:
        matching_workspaces = matching_workspaces.exclude(pk=workspace.pk)
    if matching_workspaces.exists():
        raise _seed_conflict("The demo workspace name is already in use.")

    external_invites = Invitation.objects.all()
    if workspace is not None:
        external_invites = external_invites.exclude(workspace=workspace)

    for username, email in DEMO_USER_SPECS:
        # Even a fresh demo account must not take over a reserved email with
        # an invitation history in another workspace.
        if external_invites.filter(email__iexact=email).exists():
            raise _seed_conflict("A reserved demo email is associated with another workspace.")
        candidates = User.objects.filter(Q(username__iexact=username) | Q(email__iexact=email))
        user = users.get(username)
        if user is not None:
            if user.username != username or user.email != email:
                raise _seed_conflict("A registered demo user's identity has changed.")
            if (
                user.is_staff or user.is_superuser or user.groups.exists()
                or user.user_permissions.exists()
            ):
                raise _seed_conflict("A registered demo user has administrative privileges.")
            candidates = candidates.exclude(pk=user.pk)
        if candidates.exists():
            raise _seed_conflict("A reserved demo username or email is already in use.")


def _check_fixture_isolation(workspace: Workspace, users: dict) -> None:
    """Refuse refresh or reset if the registered fixture now intersects real data."""
    user_ids = [user.pk for user in users.values()]
    # Removing a demo user must not cascade, clear, or rewrite records in a
    # different workspace, and changing its credentials must not grant access
    # to any such workspace. Cover current and retained historical relations.
    outside_refs = (
        Workspace.objects.filter(owner_id__in=user_ids).exclude(pk=workspace.pk),
        Membership.objects.filter(user_id__in=user_ids).exclude(workspace=workspace),
        Project.objects.filter(created_by_id__in=user_ids).exclude(workspace=workspace),
        Task.objects.filter(Q(created_by_id__in=user_ids) | Q(assignee_id__in=user_ids))
        .exclude(project__workspace=workspace),
        Comment.objects.filter(author_id__in=user_ids).exclude(task__project__workspace=workspace),
        Invitation.objects.filter(invited_by_id__in=user_ids).exclude(workspace=workspace),
        ActivityLog.objects.filter(actor_id__in=user_ids).exclude(workspace=workspace),
    )
    if any(query.exists() for query in outside_refs):
        raise _seed_conflict("A registered demo user is connected to another workspace.")

    foreign_refs = (
        Membership.objects.filter(workspace=workspace).exclude(user_id__in=user_ids),
        Project.objects.filter(workspace=workspace).exclude(created_by_id__in=user_ids),
        Task.objects.filter(project__workspace=workspace).exclude(created_by_id__in=user_ids),
        Task.objects.filter(project__workspace=workspace, assignee__isnull=False)
        .exclude(assignee_id__in=user_ids),
        Comment.objects.filter(task__project__workspace=workspace).exclude(author_id__in=user_ids),
        Invitation.objects.filter(workspace=workspace).exclude(invited_by_id__in=user_ids),
        ActivityLog.objects.filter(workspace=workspace, actor__isnull=False)
        .exclude(actor_id__in=user_ids),
    )
    if any(query.exists() for query in foreign_refs):
        raise _seed_conflict("The registered demo workspace contains another user's data.")


@transaction.atomic
def seed_demo_data(*, password: str = DEFAULT_DEMO_PASSWORD, reset: bool = False) -> dict:
    summary = {
        "users": 0,
        "workspace": 0,
        "memberships": 0,
        "projects": 0,
        "tasks": 0,
        "comments": 0,
        "invitations": 0,
        "reset": 0,
    }
    state, _ = DemoSeedState.objects.select_for_update().get_or_create(pk=1)
    workspace, users = _load_fixture(state)
    _check_fixture_identity(workspace, users)
    if workspace is not None:
        _check_fixture_isolation(workspace, users)

    if reset:
        if workspace is not None:
            delete_workspace(workspace=workspace, actor=users["demo_ui"])
            User.objects.filter(pk__in=[user.pk for user in users.values()]).delete()
        workspace, users = None, {}
        summary["reset"] = 1

    users = ensure_demo_users(users=users, password=password, summary=summary)
    if workspace is None:
        workspace = create_workspace(owner=users["demo_ui"], name="North Star Studio")
        if workspace.slug != DEMO_WORKSPACE_SLUG:
            raise _seed_conflict("The demo workspace name was concurrently claimed.")
        summary["workspace"] += 1
        state.workspace = workspace
        for field, (username, _) in zip(DEMO_STATE_FIELDS, DEMO_USER_SPECS, strict=True):
            setattr(state, field, users[username])
        state.save(update_fields=["workspace", *DEMO_STATE_FIELDS])
    ensure_demo_memberships(workspace=workspace, users=users, summary=summary)
    ensure_demo_projects(workspace=workspace, users=users, summary=summary)
    ensure_demo_invitation(workspace=workspace, invited_by=users["demo_ui"], summary=summary)
    logger.info(
        "seed_demo_data_completed",
        extra=context_extra(
            workspace=workspace.slug,
            user=users["demo_ui"].username,
            action="seed_demo_data",
        ),
    )
    return {
        **summary,
        "workspace_slug": workspace.slug,
        "users_list": sorted(users),
        "password": password,
    }


def ensure_demo_users(*, users: dict, password: str, summary: dict) -> dict:
    for username, email in DEMO_USER_SPECS:
        user = users.get(username)
        if user is None:
            # Never adopt an existing row; a concurrent username collision
            # aborts the surrounding transaction.
            user = User.objects.create_user(username=username, email=email, password=password)
            summary["users"] += 1
        else:
            user.set_password(password)
            user.save(update_fields=["password"])
        users[username] = user
    return users


def ensure_demo_memberships(*, workspace: Workspace, users: dict[str, User], summary: dict) -> None:
    membership_specs = (
        ("demo_ui", MembershipRole.OWNER),
        ("ops_admin", MembershipRole.ADMIN),
        ("teammate", MembershipRole.MEMBER),
    )
    for username, role in membership_specs:
        membership, created = Membership.objects.get_or_create(
            workspace=workspace,
            user=users[username],
            defaults={"role": role},
        )
        if membership.role != role:
            membership.role = role
            membership.save(update_fields=["role"])
        if created:
            summary["memberships"] += 1

    Membership.objects.filter(
        workspace=workspace,
        role=MembershipRole.OWNER,
    ).exclude(user=users["demo_ui"]).update(role=MembershipRole.ADMIN)

    if workspace.owner_id != users["demo_ui"].id:
        workspace.owner = users["demo_ui"]
        workspace.save(update_fields=["owner", "updated_at"])


def ensure_demo_projects(*, workspace: Workspace, users: dict[str, User], summary: dict) -> None:
    launch_project = ensure_project(
        workspace=workspace,
        name="Launch Website Refresh",
        description="Marketing site cleanup, content polish, and analytics alignment.",
        actor=users["demo_ui"],
        summary=summary,
    )
    agent_project = ensure_project(
        workspace=workspace,
        name="Agent Intake",
        description="Operational automation and Codex-first workflow hardening.",
        actor=users["demo_ui"],
        summary=summary,
    )
    ops_project = ensure_project(
        workspace=workspace,
        name="Ops Cleanup Sprint",
        description="Archived project used to validate read-only operational behavior.",
        actor=users["demo_ui"],
        summary=summary,
    )

    today = timezone.localdate()
    launch_tasks = (
        {
            "title": "Finalize launch checklist",
            "description": "Close remaining launch blockers and confirm release readiness.",
            "priority": TaskPriority.HIGH,
            "assignee": users["teammate"],
            "status": TaskStatus.IN_PROGRESS,
            "due_date": today,
        },
        {
            "title": "Prepare analytics QA",
            "description": "Verify event names, dashboards, and conversion funnels.",
            "priority": TaskPriority.MEDIUM,
            "assignee": users["teammate"],
            "status": TaskStatus.TODO,
            "due_date": today + timedelta(days=2),
        },
        {
            "title": "Archive outdated landing assets",
            "description": "Remove stale media and archive previous launch artifacts.",
            "priority": TaskPriority.LOW,
            "assignee": users["ops_admin"],
            "status": TaskStatus.DONE,
            "due_date": today - timedelta(days=1),
        },
    )
    agent_tasks = (
        {
            "title": "Add MCP bootstrap notes",
            "description": "Document the local MCP bootstrap flow for Codex.",
            "priority": TaskPriority.HIGH,
            "assignee": users["ops_admin"],
            "status": TaskStatus.DONE,
            "due_date": today - timedelta(days=2),
        },
        {
            "title": "Add structured request examples",
            "description": "Show high-signal agent request examples for demo scenarios.",
            "priority": TaskPriority.MEDIUM,
            "assignee": users["teammate"],
            "status": TaskStatus.DONE,
            "due_date": today - timedelta(days=1),
        },
        {
            "title": "Publish plugin smoke tests",
            "description": "Validate plugin-driven list/create/update workflows end to end.",
            "priority": TaskPriority.HIGH,
            "assignee": users["teammate"],
            "status": TaskStatus.TODO,
            "due_date": today + timedelta(days=3),
        },
    )
    ops_tasks = (
        {
            "title": "Document archived cleanup outcomes",
            "description": "Preserve a closed sprint task in an archived project.",
            "priority": TaskPriority.MEDIUM,
            "assignee": users["ops_admin"],
            "status": TaskStatus.DONE,
            "due_date": today - timedelta(days=5),
        },
    )

    created_launch_tasks = ensure_tasks(
        project=launch_project,
        task_specs=launch_tasks,
        actor=users["demo_ui"],
        summary=summary,
    )
    ensure_tasks(
        project=agent_project,
        task_specs=agent_tasks,
        actor=users["demo_ui"],
        summary=summary,
    )
    ensure_tasks(
        project=ops_project,
        task_specs=ops_tasks,
        actor=users["demo_ui"],
        summary=summary,
    )

    if created_launch_tasks:
        first_task = created_launch_tasks[0]
    else:
        first_task = Task.objects.get(project=launch_project, slug="finalize-launch-checklist")

    ensure_comment(
        task=first_task,
        author=users["teammate"],
        text="Analytics QA is blocked on the final tag review.",
        summary=summary,
    )
    ensure_comment(
        task=first_task,
        author=users["demo_ui"],
        text="Release checklist updated after stakeholder sign-off.",
        summary=summary,
    )

    if not ops_project.is_archived:
        archive_project(project=ops_project, actor=users["demo_ui"])


def ensure_project(
    *,
    workspace: Workspace,
    name: str,
    description: str,
    actor,
    summary: dict,
) -> Project:
    project = Project.objects.filter(workspace=workspace, name=name).first()
    if project is None:
        project = create_project(
            workspace=workspace,
            name=name,
            description=description,
            created_by=actor,
        )
        summary["projects"] += 1
    elif project.description != description:
        project.description = description
        project.save(update_fields=["description", "updated_at"])
    return project


def ensure_tasks(
    *,
    project: Project,
    task_specs: tuple[dict, ...],
    actor,
    summary: dict,
) -> list[Task]:
    tasks: list[Task] = []
    for spec in task_specs:
        task = Task.objects.filter(project=project, title=spec["title"]).first()
        if task is None:
            if project.is_archived:
                raise ValueError(
                    "Archived seed project "
                    f"{project.slug} is missing task {spec['title']!r}."
                )
            task = create_task(
                project=project,
                title=spec["title"],
                description=spec["description"],
                priority=spec["priority"],
                due_date=spec["due_date"],
                assignee=spec["assignee"],
                created_by=actor,
            )
            task = update_task(
                task=task,
                actor=actor,
                status=spec["status"],
            )
            summary["tasks"] += 1
        elif not project.is_archived:
            task = update_task(
                task=task,
                actor=actor,
                description=spec["description"],
                priority=spec["priority"],
                due_date=spec["due_date"],
                assignee=spec["assignee"],
                status=spec["status"],
            )
        tasks.append(task)
    return tasks


def ensure_comment(*, task: Task, author, text: str, summary: dict) -> Comment:
    comment = Comment.objects.filter(task=task, author=author, text=text, is_deleted=False).first()
    if comment is None:
        comment = add_comment(task=task, author=author, text=text)
        summary["comments"] += 1
    return comment


def ensure_demo_invitation(*, workspace: Workspace, invited_by, summary: dict) -> Invitation:
    invitation = Invitation.objects.filter(
        workspace=workspace,
        email="newhire@example.com",
        accepted_at__isnull=True,
    ).first()
    if invitation is None:
        invitation = create_invitation(
            workspace=workspace,
            email="newhire@example.com",
            role=MembershipRole.MEMBER,
            invited_by=invited_by,
        )
        summary["invitations"] += 1
    return invitation
