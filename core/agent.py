import re
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils.dateparse import parse_date
from django.utils.text import slugify

from core.exceptions import DomainError
from projects.models import Project
from projects.selectors import get_workspace_projects
from projects.services import create_project
from tasks.models import TaskPriority, TaskStatus
from tasks.selectors import get_project_tasks
from tasks.services import UNSET, create_task, update_task
from tasks.url_identity import is_task_url_reserved
from workspaces.models import Membership, Workspace
from workspaces.selectors import get_user_workspaces, get_workspace_members

User = get_user_model()

KEY_ALIASES = {
    "workspace": "workspace",
    "workspace_slug": "workspace",
    "workspace_ref": "workspace",
    "воркспейс": "workspace",
    "пространство": "workspace",
    "project": "project",
    "project_slug": "project",
    "project_ref": "project",
    "проект": "project",
    "task": "task",
    "task_slug": "task",
    "task_ref": "task",
    "задача": "task",
    "title": "title",
    "название": "title",
    "name": "name",
    "имя": "name",
    "description": "description",
    "описание": "description",
    "priority": "priority",
    "приоритет": "priority",
    "due_date": "due_date",
    "due-date": "due_date",
    "deadline": "due_date",
    "срок": "due_date",
    "дедлайн": "due_date",
    "assignee": "assignee",
    "assignee_ref": "assignee",
    "исполнитель": "assignee",
    "status": "status",
    "статус": "status",
    "action": "action",
    "действие": "action",
    "task_action": "task_action",
    "действие_для_задач": "task_action",
}

ACTION_ALIASES = {
    "create_project": "create_project",
    "create project": "create_project",
    "создать_проект": "create_project",
    "создать проект": "create_project",
    "create_task": "create_task",
    "create task": "create_task",
    "создать_задачу": "create_task",
    "создать задачу": "create_task",
    "update_task": "update_task",
    "update task": "update_task",
    "обновить_задачу": "update_task",
    "обновить задачу": "update_task",
    "close_task": "close_task",
    "close task": "close_task",
    "закрыть_задачу": "close_task",
    "закрыть задачу": "close_task",
}

PRIORITY_ALIASES = {
    "low": "low",
    "низкий": "low",
    "medium": "medium",
    "средний": "medium",
    "high": "high",
    "высокий": "high",
}

STATUS_ALIASES = {
    "todo": "todo",
    "to_do": "todo",
    "to do": "todo",
    "к_выполнению": "todo",
    "к выполнению": "todo",
    "in_progress": "in_progress",
    "in progress": "in_progress",
    "в_работе": "in_progress",
    "в работе": "in_progress",
    "done": "done",
    "готово": "done",
    "завершено": "done",
}


@dataclass(frozen=True)
class AgentParsedRequest:
    action: str
    workspace: str | None = None
    project: str | None = None
    task: str | None = None
    title: str | None = None
    name: str | None = None
    description: str = ""
    priority: str | None = None
    due_date: date | None = None
    assignee: str | None = None
    status: str | None = None


def list_workspaces_for_agent(*, actor_ref: str) -> list[dict]:
    actor = resolve_actor(actor_ref=actor_ref)
    workspaces = get_user_workspaces(actor).order_by("name")
    return [
        {
            "slug": workspace.slug,
            "ref": stable_ref(workspace),
            "name": workspace.name,
            "owner": workspace.owner.username,
        }
        for workspace in workspaces
    ]


def list_projects_for_agent(*, actor_ref: str, workspace_ref: str) -> list[dict]:
    actor = resolve_actor(actor_ref=actor_ref)
    workspace = resolve_workspace(actor=actor, workspace_ref=workspace_ref)
    projects = get_workspace_projects(workspace=workspace).order_by("name")
    return [
        {
            "slug": project.slug,
            "ref": stable_ref(project),
            "name": project.name,
            "is_archived": project.is_archived,
        }
        for project in projects
    ]


def list_members_for_agent(*, actor_ref: str, workspace_ref: str) -> list[dict]:
    actor = resolve_actor(actor_ref=actor_ref)
    workspace = resolve_workspace(actor=actor, workspace_ref=workspace_ref)
    memberships = get_workspace_members(workspace=workspace).order_by("user__username")
    return [
        {
            "username": membership.user.username,
            "ref": stable_ref(membership.user),
            "email": membership.user.email,
            "role": membership.role,
        }
        for membership in memberships
    ]


def list_tasks_for_agent(*, actor_ref: str, workspace_ref: str, project_ref: str) -> list[dict]:
    actor = resolve_actor(actor_ref=actor_ref)
    workspace = resolve_workspace(actor=actor, workspace_ref=workspace_ref)
    project = resolve_project(actor=actor, workspace=workspace, project_ref=project_ref)
    tasks = get_project_tasks(project=project).prefetch_related(None).order_by("created_at")
    return [
        {
            "slug": task.slug,
            "ref": stable_ref(task),
            "title": task.title,
            "status": task.status,
            "priority": task.priority,
            "assignee": task.assignee.username if task.assignee else None,
            "assignee_ref": f"id:{task.assignee_id}" if task.assignee_id else None,
        }
        for task in tasks
    ]


@transaction.atomic
def create_project_for_agent(
    *,
    actor_ref: str,
    workspace_ref: str,
    name: str,
    description: str = "",
) -> Project:
    actor = resolve_actor(actor_ref=actor_ref)
    workspace = resolve_workspace(actor=actor, workspace_ref=workspace_ref, strict=True)
    try:
        workspace = Workspace.objects.select_for_update().get(pk=workspace.pk)
    except Workspace.DoesNotExist as exc:
        raise DomainError("Workspace no longer exists.") from exc
    return create_project(
        workspace=workspace,
        name=name,
        description=description,
        created_by=actor,
    )


def create_task_for_agent(
    *,
    actor_ref: str,
    workspace_ref: str,
    project_ref: str,
    title: str,
    description: str = "",
    priority: str | None = None,
    due_date: date | str | None = None,
    assignee_ref: str | None = None,
    status: str | None = None,
):
    actor = resolve_actor(actor_ref=actor_ref)
    workspace = resolve_workspace(actor=actor, workspace_ref=workspace_ref, strict=True)
    project = resolve_project(
        actor=actor, workspace=workspace, project_ref=project_ref, strict=True
    )
    assignee = (
        resolve_workspace_user(workspace=workspace, user_ref=assignee_ref, strict=True)
        if assignee_ref
        else None
    )
    due_date_value = parse_optional_date(due_date) if isinstance(due_date, str) else due_date
    effective_priority = TaskPriority.MEDIUM if priority is None else priority
    effective_status = status or TaskStatus.TODO

    return create_task(
        project=project,
        title=title,
        description=description,
        priority=effective_priority,
        due_date=due_date_value,
        assignee=assignee,
        created_by=actor,
        status=effective_status,
    )


def update_task_for_agent(
    *,
    actor_ref: str,
    workspace_ref: str,
    project_ref: str,
    task_ref: str,
    title: str | None = None,
    description: str | None = None,
    priority: str | None = None,
    due_date: date | str | None = None,
    assignee_ref: str | None = None,
    status: str | None = None,
):
    actor = resolve_actor(actor_ref=actor_ref)
    workspace = resolve_workspace(actor=actor, workspace_ref=workspace_ref, strict=True)
    project = resolve_project(
        actor=actor, workspace=workspace, project_ref=project_ref, strict=True
    )
    task = resolve_task(project=project, task_ref=task_ref, strict=True)

    assignee = UNSET
    if assignee_ref is not None:
        assignee = (
            resolve_workspace_user(workspace=workspace, user_ref=assignee_ref, strict=True)
            if assignee_ref
            else None
        )

    due_date_value = UNSET
    if due_date is not None:
        due_date_value = parse_optional_date(due_date) if isinstance(due_date, str) else due_date

    return update_task(
        task=task,
        actor=actor,
        title=title if title is not None else UNSET,
        description=description if description is not None else UNSET,
        priority=priority if priority is not None else UNSET,
        due_date=due_date_value,
        assignee=assignee,
        status=status if status is not None else UNSET,
    )


def close_task_for_agent(
    *,
    actor_ref: str,
    workspace_ref: str,
    project_ref: str,
    task_ref: str,
):
    return update_task_for_agent(
        actor_ref=actor_ref,
        workspace_ref=workspace_ref,
        project_ref=project_ref,
        task_ref=task_ref,
        status=TaskStatus.DONE,
    )


def execute_agent_request(*, actor_ref: str, request_text: str) -> dict:
    return _execute_parsed_request(
        actor_ref=actor_ref, parsed_request=parse_agent_request(request_text=request_text)
    )


def _execute_parsed_request(*, actor_ref: str, parsed_request: AgentParsedRequest) -> dict:
    if parsed_request.action == "create_project":
        if not parsed_request.workspace or not parsed_request.name:
            raise DomainError("Project requests require workspace and name.")
        project = create_project_for_agent(
            actor_ref=actor_ref,
            workspace_ref=parsed_request.workspace,
            name=parsed_request.name,
            description=parsed_request.description,
        )
        return {
            "action": parsed_request.action,
            **project_payload(project),
        }

    if parsed_request.action == "create_task":
        if not parsed_request.workspace or not parsed_request.project or not parsed_request.title:
            raise DomainError("Task requests require workspace, project, and title.")
        task = create_task_for_agent(
            actor_ref=actor_ref,
            workspace_ref=parsed_request.workspace,
            project_ref=parsed_request.project,
            title=parsed_request.title,
            description=parsed_request.description,
            priority=parsed_request.priority,
            due_date=parsed_request.due_date,
            assignee_ref=parsed_request.assignee,
            status=parsed_request.status,
        )
        return _task_payload(action=parsed_request.action, task=task)

    if not parsed_request.workspace or not parsed_request.project or not parsed_request.task:
        raise DomainError("Task update requests require workspace, project, and task.")

    if parsed_request.action == "close_task":
        task = close_task_for_agent(
            actor_ref=actor_ref,
            workspace_ref=parsed_request.workspace,
            project_ref=parsed_request.project,
            task_ref=parsed_request.task,
        )
    else:
        task = update_task_for_agent(
            actor_ref=actor_ref,
            workspace_ref=parsed_request.workspace,
            project_ref=parsed_request.project,
            task_ref=parsed_request.task,
            title=parsed_request.title,
            description=parsed_request.description or None,
            priority=parsed_request.priority,
            due_date=parsed_request.due_date,
            assignee_ref=parsed_request.assignee,
            status=parsed_request.status,
        )
    return _task_payload(action=parsed_request.action, task=task)


def preview_agent_request(*, actor_ref: str, request_text: str) -> dict:
    return _preview_agent_request(
        actor_ref=actor_ref,
        request_text=request_text,
        planned_projects={},
    )


def _preview_agent_request(
    *,
    actor_ref: str,
    request_text: str,
    planned_projects: dict[str, tuple[str, str]],
    block_number: int = 1,
) -> dict:
    actor = resolve_actor(actor_ref=actor_ref)
    parsed_request = parse_agent_request(request_text=request_text)
    payload = {
        "action": parsed_request.action,
        "actor": actor.username,
        "workspace": parsed_request.workspace,
        "project": parsed_request.project,
        "task": parsed_request.task,
        "title": parsed_request.title,
        "name": parsed_request.name,
        "description": parsed_request.description,
        "priority": parsed_request.priority,
        "due_date": parsed_request.due_date.isoformat() if parsed_request.due_date else None,
        "assignee": parsed_request.assignee,
        "status": parsed_request.status,
    }

    workspace = None
    if parsed_request.workspace:
        workspace = resolve_workspace(actor=actor, workspace_ref=parsed_request.workspace)
        payload["workspace_slug"] = workspace.slug
        payload["workspace_ref"] = stable_ref(workspace)

    if parsed_request.action == "create_project" and workspace and parsed_request.name:
        project_slug = slugify(parsed_request.name)
        project_alias = f"new:{block_number}"
        planned_projects[project_alias] = (stable_ref(workspace), project_slug)
        payload["project_slug"] = project_slug
        payload["project_ref"] = project_alias

    project = None
    if workspace and parsed_request.project:
        if parsed_request.project.startswith("new:"):
            plan = planned_projects.get(parsed_request.project)
            if plan is None or plan[0] != stable_ref(workspace):
                raise DomainError(
                    "A new project reference must target an earlier creation in this workspace."
                )
            if parsed_request.action != "create_task":
                raise DomainError("New project references are only supported for task creation.")
            payload["project_slug"] = plan[1]
            payload["project_ref"] = parsed_request.project
        else:
            project = resolve_project(
                actor=actor, workspace=workspace, project_ref=parsed_request.project
            )
            payload["project_slug"] = project.slug
            payload["project_ref"] = stable_ref(project)

    if parsed_request.task:
        if project is None:
            raise DomainError("Task previews require an existing workspace and project.")
        task = resolve_task(project=project, task_ref=parsed_request.task)
        payload["task_slug"] = task.slug
        payload["task_ref"] = stable_ref(task)

    if parsed_request.workspace and parsed_request.assignee:
        if workspace is None:
            workspace = resolve_workspace(actor=actor, workspace_ref=parsed_request.workspace)
        assignee = resolve_workspace_user(workspace=workspace, user_ref=parsed_request.assignee)
        payload["assignee_username"] = assignee.username
        payload["assignee_ref"] = stable_ref(assignee)
    return payload


def execute_agent_batch_request(
    *,
    actor_ref: str,
    request_text: str,
    preview: bool = False,
) -> list[dict]:
    request_chunks = expand_agent_request_text(request_text=request_text)
    if not request_chunks:
        raise DomainError("No agent requests were found in the batch payload.")
    if preview:
        planned_projects: dict[str, tuple[str, str]] = {}
        return [
            _preview_agent_request(
                actor_ref=actor_ref,
                request_text=request_chunk,
                planned_projects=planned_projects,
                block_number=block_number,
            )
            for block_number, request_chunk in enumerate(request_chunks, 1)
        ]

    # A same-batch alias points to the exact row created earlier, never its
    # predicted slug or a name. Roll back the batch if any target is invalid.
    results = []
    created_projects = {}
    with transaction.atomic():
        for block_number, request_chunk in enumerate(request_chunks, 1):
            parsed = parse_agent_request(request_text=request_chunk)
            if parsed.project and parsed.project.startswith("new:"):
                project = created_projects.get(parsed.project)
                if (
                    parsed.action != "create_task"
                    or project is None
                    or (parsed.workspace or "").strip() != project["workspace_ref"]
                ):
                    raise DomainError(
                        "A new project reference must target an earlier creation in this workspace."
                    )
                parsed = replace(parsed, project=project["project_ref"])
            result = _execute_parsed_request(actor_ref=actor_ref, parsed_request=parsed)
            if parsed.action == "create_project":
                created_projects[f"new:{block_number}"] = result
            results.append(result)
    return results


def execute_agent_file_request(
    *,
    actor_ref: str,
    file_path: str,
    preview: bool = False,
) -> list[dict]:
    path = Path(file_path).expanduser()
    if not path.exists():
        raise DomainError(f'Agent request file "{file_path}" was not found.')
    if not path.is_file():
        raise DomainError(f'Agent request path "{file_path}" is not a file.')
    request_text = path.read_text(encoding="utf-8")
    return execute_agent_batch_request(
        actor_ref=actor_ref,
        request_text=request_text,
        preview=preview,
    )


def parse_agent_request(*, request_text: str) -> AgentParsedRequest:
    normalized_request = request_text.lstrip("\ufeff").strip()
    lower_request = normalized_request.lower()
    mapping = _parse_key_value_request(normalized_request)

    action = normalize_action(mapping.get("action") or _infer_action(lower_request))
    if action not in {"create_project", "create_task", "update_task", "close_task"}:
        raise DomainError("Could not determine which automation action to run.")

    workspace = mapping.get("workspace") or _extract_quoted_value(
        normalized_request,
        keywords=("workspace", "workspace_slug", "воркспейс", "пространство"),
    )
    project = mapping.get("project") or _extract_quoted_value(
        normalized_request,
        keywords=("project", "project_slug", "проект"),
    )
    task = mapping.get("task") or _extract_quoted_value(
        normalized_request,
        keywords=("task", "task_slug", "задача"),
    )
    title = mapping.get("title")
    # Structured updates (including expanded Markdown) only rename explicitly:
    # quoted words in a description must not implicitly become a new title.
    structured = any(key in mapping for key in KEY_ALIASES.values())
    if title is None and (action != "update_task" or not structured):
        title = _extract_quoted_value(normalized_request, keywords=("title", "название"))
    name = mapping.get("name") or _extract_quoted_value(
        normalized_request,
        keywords=("project", "name", "проект", "имя"),
    )
    description = mapping.get("description", "")
    priority = normalize_priority(mapping.get("priority"))
    due_date = parse_optional_date(mapping.get("due_date"))
    assignee = mapping.get("assignee")
    status = normalize_status(mapping.get("status"))

    if action == "create_task" and priority is None:
        priority = TaskPriority.MEDIUM
    if action == "create_task" and status is None:
        status = TaskStatus.TODO
    if action == "close_task":
        status = TaskStatus.DONE
    if priority is not None:
        validate_priority(priority)
    if status is not None:
        validate_status(status)

    if action == "create_project":
        return AgentParsedRequest(
            action=action,
            workspace=workspace,
            name=name,
            description=description,
        )

    return AgentParsedRequest(
        action=action,
        workspace=workspace,
        project=project,
        task=task,
        title=title,
        description=description,
        priority=priority,
        due_date=due_date,
        assignee=assignee,
        status=status,
    )


def split_batch_request(*, request_text: str) -> list[str]:
    chunks = [
        chunk.strip()
        for chunk in re.split(r"\n\s*---+\s*\n", request_text.strip())
        if chunk.strip()
    ]
    return chunks


def expand_agent_request_text(*, request_text: str) -> list[str]:
    batch_chunks = split_batch_request(request_text=request_text)
    if len(batch_chunks) > 1:
        return batch_chunks

    markdown_chunks = parse_markdown_brief(request_text=request_text)
    if markdown_chunks:
        return markdown_chunks

    single_chunk = request_text.strip()
    return [single_chunk] if single_chunk else []


def parse_markdown_brief(*, request_text: str) -> list[str]:
    lines = request_text.lstrip("\ufeff").splitlines()
    metadata: dict[str, str] = {}
    task_chunks: list[dict[str, str]] = []
    current_task: dict[str, str] | None = None
    saw_task_bullet = False

    for raw_line in lines:
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped:
            continue

        heading_match = re.match(r"^#{1,6}\s*(.+)$", stripped)
        if heading_match:
            stripped = heading_match.group(1).strip()

        bullet_match = re.match(r"^[-*]\s*(?:\[(?P<state>[ xX])\]\s*)?(?P<title>.*)$", stripped)
        if bullet_match and bullet_match.group("title").strip():
            saw_task_bullet = True
            current_task = {"bullet_title": bullet_match.group("title").strip()}
            if bullet_match.group("state") and bullet_match.group("state").lower() == "x":
                current_task["status"] = TaskStatus.DONE
            task_chunks.append(current_task)
            continue

        if ":" not in stripped:
            continue

        key, value = stripped.split(":", 1)
        normalized_key = normalize_key(key)
        cleaned_value = value.strip()

        if current_task is not None and normalized_key in {
            "title",
            "description",
            "priority",
            "assignee",
            "due_date",
            "status",
            "task",
            "action",
        }:
            current_task[normalized_key] = cleaned_value
            continue

        if normalized_key in {
            "workspace",
            "project",
            "action",
            "task_action",
            "name",
            "description",
        }:
            metadata[normalized_key] = cleaned_value

    if not saw_task_bullet:
        return []

    chunks: list[str] = []
    if normalize_action(metadata.get("action")) == "create_project":
        workspace = metadata.get("workspace")
        project_name = metadata.get("project") or metadata.get("name")
        if workspace and project_name:
            project_lines = [
                "action: create_project",
                f"workspace: {workspace}",
                f"name: {project_name}",
            ]
            if metadata.get("description"):
                project_lines.append(f"description: {metadata['description']}")
            chunks.append("\n".join(project_lines))

    default_task_action = normalize_action(metadata.get("task_action", "create_task"))
    for task_chunk in task_chunks:
        task_action = normalize_action(task_chunk.get("action", default_task_action))
        project_ref = (
            "new:1" if normalize_action(metadata.get("action")) == "create_project"
            else metadata.get("project", metadata.get("name", ""))
        )
        task_lines = [
            f"action: {task_action}",
            f"workspace: {metadata.get('workspace', '')}",
            f"project: {project_ref}",
        ]
        if task_action == "create_task":
            task_title = task_chunk.get("title") or task_chunk["bullet_title"]
            task_lines.append(f"title: {task_title}")
        else:
            task_reference = task_chunk.get("task")
            if not task_reference:
                raise DomainError(
                    "Task updates in Markdown require an explicit task reference from discovery."
                )
            task_lines.append(f"task: {task_reference}")
            if task_action == "update_task" and task_chunk.get("title"):
                task_lines.append(f"title: {task_chunk['title']}")
        for field_name in ("description", "priority", "assignee", "due_date", "status"):
            field_value = task_chunk.get(field_name)
            if field_value:
                task_lines.append(f"{field_name}: {field_value}")
        chunks.append("\n".join(task_lines))

    valid_chunks: list[str] = []
    for chunk in chunks:
        if "workspace: " not in chunk:
            continue
        if "action: create_project" in chunk and "name: " in chunk:
            valid_chunks.append(chunk)
            continue
        if "action: create_task" in chunk and "project: " in chunk and "title: " in chunk:
            valid_chunks.append(chunk)
            continue
        if (
            ("action: update_task" in chunk or "action: close_task" in chunk)
            and "project: " in chunk
            and "task: " in chunk
        ):
            valid_chunks.append(chunk)
    return valid_chunks


def resolve_actor(*, actor_ref: str):
    actor_ref = actor_ref.strip()
    user = User.objects.filter(username=actor_ref).first()
    if user is None:
        user = User.objects.filter(email__iexact=actor_ref).first()
    if user is None:
        raise DomainError(f'Actor "{actor_ref}" was not found.')
    return user


def stable_ref(obj) -> str:
    # Django's BigAutoField/AutoField sequence does not reuse IDs after normal
    # deletion in supported databases. No name or route component is identity.
    return f"id:{obj.pk}"


def _resolve_stable_ref(*, queryset, reference: str, kind: str):
    reference = reference.strip()
    if not re.fullmatch(r"id:[1-9][0-9]{0,18}", reference) or int(reference[3:]) > 2**63 - 1:
        raise DomainError(
            f"{kind} writes require an exact id:<pk> reference from listing or preview."
        )
    obj = queryset.filter(pk=int(reference[3:])).first()
    if obj is None:
        raise DomainError(
            f'{kind} reference "{reference}" was not found or is no longer accessible.'
        )
    return obj


def resolve_workspace(*, actor, workspace_ref: str, strict: bool = False) -> Workspace:
    queryset = get_user_workspaces(actor)
    if strict or workspace_ref.strip().startswith("id:"):
        return _resolve_stable_ref(queryset=queryset, reference=workspace_ref, kind="Workspace")
    return _resolve_workspace_from_queryset(queryset=queryset, workspace_ref=workspace_ref)


def resolve_project(
    *, actor, workspace: Workspace, project_ref: str, strict: bool = False
) -> Project:
    queryset = get_workspace_projects(workspace=workspace)
    if strict or project_ref.strip().startswith("id:"):
        return _resolve_stable_ref(queryset=queryset, reference=project_ref, kind="Project")
    return _resolve_project_from_queryset(queryset=queryset, project_ref=project_ref)


def resolve_task(*, project: Project, task_ref: str, strict: bool = False):
    queryset = get_project_tasks(project=project)
    if strict or task_ref.strip().startswith("id:"):
        return _resolve_stable_ref(queryset=queryset, reference=task_ref, kind="Task")
    task_ref = task_ref.strip()
    # Read-only callers can explicitly distinguish an intended title from a
    # route. The strict write branch above never accepts either prefix.
    if task_ref.startswith("title:"):
        title = task_ref.removeprefix("title:").strip()
        if not title:
            raise DomainError("An explicit task title must not be empty.")
        matches = list(queryset.filter(title__iexact=title)[:2])
        if len(matches) > 1:
            raise DomainError(f'Task title "{title}" is ambiguous; use an exact ID.')
        if matches:
            return matches[0]
        raise DomainError(f'Task title "{title}" was not found in project "{project.slug}".')

    explicit_slug = task_ref.startswith("slug:")
    if explicit_slug:
        task_ref = task_ref.removeprefix("slug:").strip()
    task = queryset.filter(slug=task_ref).first()
    if task is not None:
        return task
    if is_task_url_reserved(project=project, slug=task_ref):
        raise DomainError(
            f'Task reference "{task_ref}" has been retired. '
            "Use title:<title> only to explicitly discover a current task by title."
        )
    if explicit_slug:
        raise DomainError(f'Task slug "{task_ref}" was not found in project "{project.slug}".')
    exact = list(queryset.filter(title__iexact=task_ref)[:2])
    if len(exact) > 1:
        raise DomainError(f'Task reference "{task_ref}" is ambiguous.')
    if exact:
        return exact[0]

    matches = list(queryset.filter(title__icontains=task_ref).order_by("created_at")[:2])
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise DomainError(f'Task reference "{task_ref}" is ambiguous.')
    raise DomainError(f'Task "{task_ref}" was not found in project "{project.slug}".')


def resolve_workspace_user(*, workspace: Workspace, user_ref: str, strict: bool = False):
    if strict or user_ref.strip().startswith("id:"):
        return _resolve_stable_ref(
            queryset=User.objects.filter(workspace_memberships__workspace=workspace),
            reference=user_ref,
            kind="Assignee",
        )
    membership = (
        Membership.objects.filter(workspace=workspace, user__username=user_ref)
        .select_related("user")
        .first()
    )
    if membership is None:
        membership = (
            Membership.objects.filter(workspace=workspace, user__email__iexact=user_ref)
            .select_related("user")
            .first()
        )
    if membership is None:
        raise DomainError(f'Workspace user "{user_ref}" was not found.')
    return membership.user


def validate_priority(priority: str) -> None:
    valid_priorities = {choice for choice, _ in TaskPriority.choices}
    if priority not in valid_priorities:
        raise DomainError(f'Unsupported priority "{priority}".')


def validate_status(status: str) -> None:
    valid_statuses = {choice for choice, _ in TaskStatus.choices}
    if status not in valid_statuses:
        raise DomainError(f'Unsupported status "{status}".')


def parse_optional_date(raw_value: str | None) -> date | None:
    if not raw_value:
        return None
    parsed = parse_date(raw_value)
    if parsed is None:
        raise DomainError(f'Could not parse due_date "{raw_value}". Use YYYY-MM-DD.')
    return parsed


def _resolve_workspace_from_queryset(*, queryset, workspace_ref: str) -> Workspace:
    workspace_ref = workspace_ref.strip()
    workspace = queryset.filter(slug=workspace_ref).first()
    if workspace is not None:
        return workspace
    exact = list(queryset.filter(name__iexact=workspace_ref)[:2])
    if len(exact) > 1:
        raise DomainError(f'Workspace reference "{workspace_ref}" is ambiguous.')
    if exact:
        return exact[0]

    matches = list(queryset.filter(name__icontains=workspace_ref).order_by("name")[:2])
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise DomainError(f'Workspace reference "{workspace_ref}" is ambiguous.')
    raise DomainError(f'Workspace "{workspace_ref}" was not found for this actor.')


def _resolve_project_from_queryset(*, queryset, project_ref: str) -> Project:
    project_ref = project_ref.strip()
    project = queryset.filter(slug=project_ref).first()
    if project is not None:
        return project
    exact = list(queryset.filter(name__iexact=project_ref)[:2])
    if len(exact) > 1:
        raise DomainError(f'Project reference "{project_ref}" is ambiguous.')
    if exact:
        return exact[0]

    matches = list(queryset.filter(name__icontains=project_ref).order_by("name")[:2])
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise DomainError(f'Project reference "{project_ref}" is ambiguous.')
    workspace_slug = queryset.first().workspace.slug if queryset.exists() else "unknown"
    raise DomainError(
        f'Project "{project_ref}" was not found in workspace "{workspace_slug}".'
    )


def _parse_key_value_request(request_text: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for raw_line in request_text.splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        normalized_key = normalize_key(key)
        cleaned_value = value.strip().strip('"').strip("'")
        if cleaned_value:
            mapping[normalized_key] = cleaned_value
    return mapping


def _infer_action(lower_request: str) -> str:
    task_markers = ("create task", "add task", "new task")
    project_markers = ("create project", "add project", "new project")
    update_task_markers = ("update task", "edit task")
    close_task_markers = ("close task", "complete task", "done task")
    russian_task_markers = ("создай задачу", "добавь задачу", "новая задача")
    russian_project_markers = ("создай проект", "добавь проект", "новый проект")
    russian_update_markers = ("обнови задачу", "измени задачу")
    russian_close_markers = ("закрой задачу", "заверши задачу")
    if any(marker in lower_request for marker in task_markers):
        return "create_task"
    if any(marker in lower_request for marker in project_markers):
        return "create_project"
    if any(marker in lower_request for marker in update_task_markers):
        return "update_task"
    if any(marker in lower_request for marker in close_task_markers):
        return "close_task"
    if any(marker in lower_request for marker in russian_task_markers):
        return "create_task"
    if any(marker in lower_request for marker in russian_project_markers):
        return "create_project"
    if any(marker in lower_request for marker in russian_update_markers):
        return "update_task"
    if any(marker in lower_request for marker in russian_close_markers):
        return "close_task"
    return ""


def normalize_key(raw_key: str) -> str:
    normalized_key = raw_key.strip().lstrip("\ufeff").lower().replace(" ", "_")
    return KEY_ALIASES.get(normalized_key, normalized_key)


def normalize_action(raw_value: str | None) -> str | None:
    if raw_value is None:
        return None
    lowered = raw_value.strip().lower()
    underscored = lowered.replace(" ", "_")
    return ACTION_ALIASES.get(underscored, ACTION_ALIASES.get(lowered, raw_value))


def normalize_priority(raw_value: str | None) -> str | None:
    if raw_value is None:
        return None
    lowered = raw_value.strip().lower()
    underscored = lowered.replace(" ", "_")
    return PRIORITY_ALIASES.get(underscored, PRIORITY_ALIASES.get(lowered, raw_value))


def normalize_status(raw_value: str | None) -> str | None:
    if raw_value is None:
        return None
    lowered = raw_value.strip().lower()
    underscored = lowered.replace(" ", "_")
    return STATUS_ALIASES.get(underscored, STATUS_ALIASES.get(lowered, raw_value))


def _extract_quoted_value(request_text: str, *, keywords: tuple[str, ...]) -> str | None:
    for keyword in keywords:
        pattern = rf"{re.escape(keyword)}\s*[=:]?\s*[\"']([^\"']+)[\"']"
        match = re.search(pattern, request_text, flags=re.IGNORECASE)
        if match:
            return match.group(1).strip()
    return None


def project_payload(project) -> dict:
    return {
        "workspace": project.workspace.slug,
        "workspace_ref": stable_ref(project.workspace),
        "project": project.slug,
        "project_ref": stable_ref(project),
        "name": project.name,
    }


def task_payload(task) -> dict:
    return {
        "workspace": task.project.workspace.slug,
        "workspace_ref": stable_ref(task.project.workspace),
        "project": task.project.slug,
        "project_ref": stable_ref(task.project),
        "task": task.slug,
        "task_ref": stable_ref(task),
        "title": task.title,
        "status": task.status,
        "assignee_ref": f"id:{task.assignee_id}" if task.assignee_id else None,
    }


def _task_payload(*, action: str, task) -> dict:
    return {"action": action, **task_payload(task)}
