import json
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.generic import FormView, TemplateView, View

from comments.forms import CommentForm
from comments.selectors import get_task_comments
from core.exceptions import DomainError
from core.permissions import (
    can_assign_task,
    can_change_task_status,
    can_change_task_status_for_membership,
    can_create_task,
    get_workspace_membership,
    has_membership_role,
)
from core.selectors import parse_bool_query
from core.templatetags.core_tags import is_task_overdue
from core.ui_i18n import localize_ui_error
from projects.models import Project
from projects.selectors import get_workspace_project_by_slug
from tasks.forms import TaskCreateForm, TaskUpdateForm
from tasks.models import Task, TaskPriority, TaskStatus
from tasks.selectors import (
    filter_tasks,
    get_kanban_board_tasks,
    get_kanban_column_page,
    get_project_task_by_slug,
    get_project_task_candidates,
    get_project_tasks,
    get_workspace_tags,
)
from tasks.services import change_task_status, create_task, update_task


def _task_filter_values(params, *, prefix="", clear=False):
    """Normalize each UI filter independently, keeping selector/API validation strict."""

    def value(name):
        return "" if clear else params.get(prefix + name, "").strip()

    assignee = value("assignee")
    if assignee in ("none", "unassigned"):
        assignee = "unassigned"
    elif assignee:
        try:
            assignee_id = int(assignee)
            assignee = str(assignee_id) if 0 < assignee_id <= 2**63 - 1 else ""
        except ValueError:
            assignee = ""

    try:
        overdue = parse_bool_query(value("is_overdue"), param_name="is_overdue")
    except ValueError:
        overdue = None

    archived = value("is_archived")
    archived = "1" if archived in ("1", "true") else "all" if archived == "all" else "0"
    status = value("status")
    priority = value("priority")
    return {
        "search": value("search"),
        "status": status if status in TaskStatus.values else "",
        "priority": priority if priority in TaskPriority.values else "",
        "assignee": assignee,
        "tag": value("tag"),
        "is_overdue": str(overdue).lower() if overdue is not None else "",
        "is_archived": archived,
    }


def _task_filter_kwargs(filters):
    return {
        "status_value": filters["status"] or None,
        "priority": filters["priority"] or None,
        "assignee_id": filters["assignee"] or None,
        "tag_slug": filters["tag"] or None,
        "is_overdue": filters["is_overdue"] or None,
        "is_archived": {"0": False, "1": True, "all": None}[filters["is_archived"]],
        "search": filters["search"] or None,
    }


class ProjectTaskAccessMixin(LoginRequiredMixin):
    project = None

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            if request.headers.get("X-TTM-Kanban-Drag") == "true":
                return HttpResponse(_("Authentication required."), status=401)
            return self.handle_no_permission()
        try:
            self.project = get_workspace_project_by_slug(
                workspace_slug=kwargs["workspace_slug"],
                project_slug=kwargs["project_slug"],
                user=request.user,
            )
        except Project.DoesNotExist as exc:
            raise Http404(_("Project not found.")) from exc
        return super().dispatch(request, *args, **kwargs)


class TaskAccessMixin(LoginRequiredMixin):
    task = None
    allow_archived = True

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            if request.headers.get("X-TTM-Kanban-Drag") == "true":
                return HttpResponse(_("Authentication required."), status=401)
            return self.handle_no_permission()
        try:
            self.task = get_project_task_by_slug(
                workspace_slug=kwargs["workspace_slug"],
                project_slug=kwargs["project_slug"],
                task_slug=kwargs["task_slug"],
                user=request.user,
            )
        except Task.DoesNotExist as exc:
            raise Http404(_("Task not found.")) from exc
        if not self.allow_archived and self.task.project.is_archived:
            raise PermissionDenied(_("Archived projects are read-only."))
        return super().dispatch(request, *args, **kwargs)


class ProjectTaskListView(ProjectTaskAccessMixin, FormView):
    form_class = TaskCreateForm
    template_name = "tasks/task_list.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["members"] = get_project_task_candidates(project=self.project)
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        is_cleared = self.request.GET.get("clear") == "1"
        current_filters = _task_filter_values(self.request.GET, clear=is_cleared)
        filter_kwargs = _task_filter_kwargs(current_filters)

        tasks_qs = filter_tasks(get_project_tasks(project=self.project), **filter_kwargs)
        paginator = Paginator(tasks_qs, 20)
        page_obj = paginator.get_page(self.request.GET.get("page"))
        kanban_board = get_kanban_board_tasks(
            project=self.project, per_column_limit=20, **filter_kwargs
        )

        membership = get_workspace_membership(
            workspace=self.project.workspace,
            user=self.request.user,
        )
        is_workspace_admin = has_membership_role(membership, "owner", "admin")

        context["project"] = self.project
        context["tasks"] = page_obj
        context["kanban_board"] = kanban_board
        context["page_obj"] = page_obj
        context["is_paginated"] = page_obj.has_other_pages()
        context["can_create_task"] = can_create_task(project=self.project, user=self.request.user)
        context["is_project_archived"] = self.project.is_archived
        context["is_workspace_admin"] = is_workspace_admin
        context["can_change_task_status"] = is_workspace_admin
        context["project_tags"] = get_workspace_tags(workspace=self.project.workspace)
        context["members"] = get_project_task_candidates(project=self.project)
        context["current_filters"] = current_filters
        context["pagination_query"] = (
            urlencode({name: value for name, value in current_filters.items() if value}) + "&"
        )
        context["htmx_target"] = "#tasks-view-container"
        context["is_cleared"] = is_cleared
        return context

    def render_to_response(self, context, **response_kwargs):
        is_history_restore = self.request.headers.get("HX-History-Restore-Request") == "true"
        if self.request.headers.get("HX-Request") == "true" and not is_history_restore:
            target = self.request.headers.get("HX-Target")
            if target == "task-list-container":
                template = "tasks/partials/task_list_container.html"
            else:
                template = "tasks/partials/tasks_view_container.html"
            return self.response_class(
                request=self.request,
                template=template,
                context=context,
                using=self.template_engine,
                **response_kwargs,
            )
        return super().render_to_response(context, **response_kwargs)

    def form_valid(self, form):
        if not can_create_task(project=self.project, user=self.request.user):
            raise PermissionDenied(_("Task creation requires workspace membership."))

        try:
            task = create_task(
                project=self.project,
                title=form.cleaned_data["title"],
                description=form.cleaned_data["description"],
                priority=form.cleaned_data["priority"],
                due_date=form.cleaned_data["due_date"],
                assignee=form.cleaned_data["assignee"],
                created_by=self.request.user,
            )
        except DomainError as exc:
            form.add_error(None, localize_ui_error(exc))
            return self.form_invalid(form)

        messages.success(self.request, _("Task created."))
        return redirect(
            "task-detail",
            workspace_slug=task.project.workspace.slug,
            project_slug=task.project.slug,
            task_slug=task.slug,
        )


class TaskDetailView(TaskAccessMixin, TemplateView):
    template_name = "tasks/task_detail.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        comments = list(get_task_comments(task=self.task))
        membership = get_workspace_membership(
            workspace=self.task.project.workspace,
            user=self.request.user,
        )
        is_workspace_admin = has_membership_role(membership, "owner", "admin")
        context["task"] = self.task
        context["comments"] = comments
        context["comment_form"] = (
            None if (self.task.project.is_archived or self.task.is_archived) else CommentForm()
        )
        context["can_edit_task"] = not self.task.project.is_archived and not self.task.is_archived
        context["is_project_archived"] = self.task.project.is_archived
        context["is_workspace_admin"] = is_workspace_admin
        context["can_change_status"] = can_change_task_status(
            task=self.task, user=self.request.user
        )
        context["deletable_comment_ids"] = {
            comment.id
            for comment in comments
            if not self.task.project.is_archived
            and not self.task.is_archived
            and (is_workspace_admin or comment.author_id == self.request.user.id)
        }
        return context


class TaskStatusUpdateView(TaskAccessMixin, View):
    allow_archived = True

    def post(self, request, *args, **kwargs):
        is_htmx = request.headers.get("HX-Request") == "true"
        is_kanban_drag = request.headers.get("X-TTM-Kanban-Drag") == "true"
        new_status = request.POST.get("status")
        task_id = request.POST.get("task_id")

        # A stale card carries the old numeric ID even if its URL has changed.
        # Never let a status request mutate a different resolved task.
        if is_kanban_drag and not task_id:
            return HttpResponse(_("Task identity is required. Refresh the board."), status=400)
        if task_id is not None and task_id != str(self.task.pk):
            return HttpResponse(_("Task identity changed. Refresh the board."), status=409)

        if not new_status or new_status not in TaskStatus.values:
            if is_htmx or is_kanban_drag:
                return HttpResponse(_("Invalid task status."), status=400)
            messages.error(request, _("Invalid task status."))
            return redirect(
                "task-detail",
                workspace_slug=self.task.project.workspace.slug,
                project_slug=self.task.project.slug,
                task_slug=self.task.slug,
            )

        if not can_change_task_status(task=self.task, user=request.user):
            if is_htmx or is_kanban_drag:
                return HttpResponse(
                    _("Permission denied. Status change requires admin access or assignee role."),
                    status=403,
                )
            raise PermissionDenied(_("Status change requires admin access or assignee role."))

        try:
            self.task = change_task_status(task=self.task, status=new_status, actor=request.user)
        except DomainError as exc:
            if is_htmx or is_kanban_drag:
                error_msg = str(exc)
                normalized_error = error_msg.lower().rstrip(".")
                if normalized_error in ("task no longer exists", "project no longer exists"):
                    status_code = 409
                elif any(word in normalized_error for word in ("archived", "requires", "denied")):
                    status_code = 403
                else:
                    status_code = 400
                return HttpResponse(localize_ui_error(exc), status=status_code)
            messages.error(request, localize_ui_error(exc))
            return redirect(
                "task-detail",
                workspace_slug=self.task.project.workspace.slug,
                project_slug=self.task.project.slug,
                task_slug=self.task.slug,
            )

        if is_kanban_drag:
            return JsonResponse(
                {
                    "success": True,
                    "task_id": self.task.id,
                    "task_slug": self.task.slug,
                    "status": self.task.status,
                    "status_display": self.task.get_status_display(),
                    "is_overdue": is_task_overdue(self.task),
                }
            )

        if is_htmx:
            membership = get_workspace_membership(
                workspace=self.task.project.workspace,
                user=request.user,
            )
            is_workspace_admin = has_membership_role(membership, "owner", "admin")
            status_context = request.POST.get("status_context", "detail")
            if status_context not in ("board", "list", "detail"):
                status_context = "detail"
            response = render(
                request,
                "tasks/partials/task_status_dropdown.html",
                {
                    "task": self.task,
                    "can_change_status": True,
                    "is_workspace_admin": is_workspace_admin,
                    "status_context": status_context,
                },
            )
            response["HX-Trigger"] = "taskStatusChanged"
            return response

        messages.success(
            request,
            _("Task status updated to %(status)s.") % {"status": _(self.task.get_status_display())},
        )
        return redirect(
            "task-detail",
            workspace_slug=self.task.project.workspace.slug,
            project_slug=self.task.project.slug,
            task_slug=self.task.slug,
        )


class KanbanTaskQuickCreateView(ProjectTaskAccessMixin, View):
    def post(self, request, *args, **kwargs):
        is_htmx = request.headers.get("HX-Request") == "true"
        title = request.POST.get("title", "").strip()
        status = request.POST.get("status", TaskStatus.TODO).strip()
        priority = request.POST.get("priority", TaskPriority.MEDIUM).strip()

        if not title:
            if is_htmx:
                return HttpResponse(_("Task title is required."), status=400)
            messages.error(request, _("Task title is required."))
            return redirect(
                "project-task-list",
                workspace_slug=self.project.workspace.slug,
                project_slug=self.project.slug,
            )

        if len(title) > 255:
            if is_htmx:
                return HttpResponse(_("Task title cannot exceed 255 characters."), status=400)
            messages.error(request, _("Task title cannot exceed 255 characters."))
            return redirect(
                "project-task-list",
                workspace_slug=self.project.workspace.slug,
                project_slug=self.project.slug,
            )

        if status not in TaskStatus.values:
            if is_htmx:
                return HttpResponse(
                    _("Invalid task status '%(value)s'.") % {"value": status}, status=400
                )
            messages.error(request, _("Invalid task status '%(value)s'.") % {"value": status})
            return redirect(
                "project-task-list",
                workspace_slug=self.project.workspace.slug,
                project_slug=self.project.slug,
            )

        if priority not in TaskPriority.values:
            priority = TaskPriority.MEDIUM

        if not can_create_task(project=self.project, user=request.user):
            if is_htmx:
                return HttpResponse(
                    _("Permission denied. Task creation requires workspace membership."),
                    status=403,
                )
            raise PermissionDenied(_("Task creation requires workspace membership."))

        try:
            task = create_task(
                project=self.project,
                title=title,
                description="",
                priority=priority,
                due_date=None,
                assignee=None,
                status=status,
                created_by=request.user,
            )
        except DomainError as exc:
            # The service is authoritative for the initial status permission.
            forbidden = (
                "Status change requires" in str(exc)
                or "requires workspace membership" in str(exc)
                or "archived projects" in str(exc)
            )
            if is_htmx:
                return HttpResponse(localize_ui_error(exc), status=403 if forbidden else 400)
            if forbidden:
                raise PermissionDenied(localize_ui_error(exc)) from exc
            messages.error(request, localize_ui_error(exc))
            return redirect(
                "project-task-list",
                workspace_slug=self.project.workspace.slug,
                project_slug=self.project.slug,
            )

        if is_htmx:
            current_filters = _task_filter_values(request.POST, prefix="filter_")
            filtered_qs = filter_tasks(
                get_project_tasks(project=self.project), **_task_filter_kwargs(current_filters)
            )

            matches_filters = filtered_qs.filter(id=task.id).exists()

            if not matches_filters:
                response = HttpResponse("", status=200)
                response["X-TTM-Task-Created"] = "true"
                response["HX-Trigger"] = json.dumps(
                    {"showMessage": _("Task created (hidden by active filters).")}
                )
                return response

            column_count = filtered_qs.filter(status=status).count()
            membership = get_workspace_membership(
                workspace=self.project.workspace, user=request.user
            )
            is_workspace_admin = has_membership_role(membership, "owner", "admin")
            response = render(
                request,
                "tasks/partials/kanban_card.html",
                {
                    "task": task,
                    "project": self.project,
                    "can_change_task_status": can_change_task_status_for_membership(
                        task=task, user=request.user, membership=membership
                    ),
                    "is_workspace_admin": is_workspace_admin,
                    "new_column_count": column_count,
                    "column_status": status,
                    "is_new_card": True,
                },
            )
            response["X-TTM-Task-Created"] = "true"
            response["HX-Trigger"] = json.dumps({"showMessage": _("Task created.")})
            return response

        messages.success(request, _("Task created."))
        return redirect(
            "project-task-list",
            workspace_slug=self.project.workspace.slug,
            project_slug=self.project.slug,
        )


class KanbanColumnLoadMoreView(ProjectTaskAccessMixin, View):
    def get(self, request, *args, **kwargs):
        status = request.GET.get("status", "").strip()
        if status not in TaskStatus.values:
            return HttpResponse(_("Invalid status."), status=400)

        cursor = request.GET.get("cursor", "").strip() or None

        try:
            offset = max(0, int(request.GET.get("offset", 0)))
        except (ValueError, TypeError):
            offset = 0

        try:
            limit = min(50, max(1, int(request.GET.get("limit", 20))))
        except (ValueError, TypeError):
            limit = 20

        current_filters = _task_filter_values(request.GET)
        filter_kwargs = _task_filter_kwargs(current_filters)
        filter_kwargs.pop("status_value")  # The requested column is already validated.
        page_data = get_kanban_column_page(
            project=self.project,
            status=status,
            cursor=cursor,
            offset=offset,
            limit=limit,
            **filter_kwargs,
        )

        membership = get_workspace_membership(
            workspace=self.project.workspace,
            user=request.user,
        )
        is_workspace_admin = has_membership_role(membership, "owner", "admin")

        context = {
            "project": self.project,
            "status": status,
            "tasks": page_data["tasks"],
            "has_more": page_data["has_more"],
            "next_cursor": page_data["next_cursor"],
            "next_offset": page_data["next_offset"],
            "remaining_count": page_data["remaining_count"],
            "is_workspace_admin": is_workspace_admin,
            "can_change_task_status": is_workspace_admin,
            "current_filters": current_filters,
        }
        return render(request, "tasks/partials/kanban_column_slice.html", context)


class TaskUpdateView(TaskAccessMixin, FormView):
    allow_archived = False
    form_class = TaskUpdateForm
    template_name = "tasks/task_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["task"] = self.task
        kwargs["members"] = get_project_task_candidates(project=self.task.project)
        return kwargs

    def form_valid(self, form):
        try:
            if form.cleaned_data["assignee"] != self.task.assignee:
                if not can_assign_task(task=self.task, user=self.request.user):
                    raise PermissionDenied(_("Task assignment requires admin access."))

            if form.cleaned_data["status"] != self.task.status:
                if not can_change_task_status(task=self.task, user=self.request.user):
                    raise PermissionDenied(
                        _("Status change requires admin access or assignee role.")
                    )
            self.task = update_task(
                task=self.task,
                actor=self.request.user,
                title=form.cleaned_data["title"],
                description=form.cleaned_data["description"],
                priority=form.cleaned_data["priority"],
                due_date=form.cleaned_data["due_date"],
                assignee=form.cleaned_data["assignee"],
                status=form.cleaned_data["status"],
            )
        except DomainError as exc:
            form.add_error(None, localize_ui_error(exc))
            return self.form_invalid(form)

        messages.success(self.request, _("Task updated."))
        return redirect(
            "task-detail",
            workspace_slug=self.task.project.workspace.slug,
            project_slug=self.task.project.slug,
            task_slug=self.task.slug,
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["task"] = self.task
        return context
