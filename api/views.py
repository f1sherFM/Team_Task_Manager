from django.http import Http404
from rest_framework import generics, mixins, status, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.filters import OrderingFilter
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from activity.selectors import filter_activity_logs, get_user_activity, get_workspace_activity
from api.permissions import (
    CommentPermission,
    MembershipManagementPermission,
    ProjectArchivePermission,
    ProjectPermission,
    TaskArchivePermission,
    TaskChecklistPermission,
    TaskPermission,
    WorkspaceInvitationPermission,
    WorkspaceOwnershipTransferPermission,
    WorkspacePermission,
    WorkspaceTagPermission,
)
from api.serializers import (
    ActivityLogSerializer,
    CommentSerializer,
    InvitationAcceptSerializer,
    InvitationRevokeSerializer,
    InvitationSerializer,
    MembershipSerializer,
    ProjectArchiveSerializer,
    ProjectSerializer,
    TaskArchiveSerializer,
    TaskBulkUpdateSerializer,
    TaskChecklistItemSerializer,
    TaskChecklistReorderSerializer,
    TaskSerializer,
    TaskTagSerializer,
    WorkspaceOwnershipTransferSerializer,
    WorkspaceSerializer,
)
from comments.models import Comment
from comments.selectors import filter_comments, get_user_comments
from comments.services import soft_delete_comment
from core.exceptions import DomainError, DomainPermissionError
from core.selectors import parse_bool_query
from projects.models import Project
from projects.selectors import filter_projects, get_workspace_project_by_slug
from tasks.models import Task, TaskChecklistItem, TaskTag
from tasks.selectors import (
    filter_tasks,
    get_project_task_by_slug,
    get_task_checklist_item_by_id,
    get_task_checklist_items,
    get_workspace_tag_by_id,
    get_workspace_tags,
)
from tasks.services import (
    delete_checklist_item,
    delete_task,
    delete_task_tag,
    toggle_checklist_item,
)
from workspaces.models import Invitation, Membership, Workspace
from workspaces.selectors import (
    get_invitation_by_token,
    get_user_workspace_by_slug,
    get_user_workspaces,
    get_workspace_invitation_by_id,
    get_workspace_invitations,
    get_workspace_membership_by_id,
)
from workspaces.services import remove_membership


class WorkspaceViewSet(
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = WorkspaceSerializer
    permission_classes = [WorkspacePermission]
    lookup_field = "slug"
    queryset = Workspace.objects.none()

    def get_queryset(self):
        return get_user_workspaces(self.request.user)


class ProjectViewSet(
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = ProjectSerializer
    permission_classes = [ProjectPermission]
    lookup_field = "slug"
    filter_backends = [OrderingFilter]
    ordering_fields = ["created_at"]

    def get_queryset(self):
        from projects.selectors import get_user_projects

        queryset = get_user_projects(self.request.user)
        try:
            return filter_projects(
                queryset,
                workspace_slug=self.request.query_params.get("workspace"),
                created_by_id=self.request.query_params.get("created_by"),
                is_archived=parse_bool_query(
                    self.request.query_params.get("is_archived"),
                    param_name="is_archived",
                ),
                search=self.request.query_params.get("q"),
            )
        except ValueError as exc:
            raise ValidationError({"detail": str(exc)}) from exc


class TaskViewSet(
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = TaskSerializer
    permission_classes = [TaskPermission]
    lookup_field = "slug"
    filter_backends = [OrderingFilter]
    ordering_fields = ["created_at"]

    def get_queryset(self):
        from tasks.selectors import get_user_tasks

        queryset = get_user_tasks(self.request.user)
        try:
            return filter_tasks(
                queryset,
                workspace_slug=self.request.query_params.get("workspace"),
                project_slug=self.request.query_params.get("project"),
                status_value=self.request.query_params.get("status"),
                priority=self.request.query_params.get("priority"),
                assignee_id=self.request.query_params.get("assignee"),
                created_by_id=self.request.query_params.get("created_by"),
                due_before=self.request.query_params.get("due_before"),
                due_after=self.request.query_params.get("due_after"),
                is_overdue=self.request.query_params.get("is_overdue"),
                search=self.request.query_params.get("q"),
            )
        except ValueError as exc:
            raise ValidationError({"detail": str(exc)}) from exc


class CommentViewSet(
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = CommentSerializer
    permission_classes = [CommentPermission]
    queryset = Comment.objects.none()

    def get_queryset(self):
        queryset = get_user_comments(self.request.user)
        try:
            return filter_comments(
                queryset,
                task_slug=self.request.query_params.get("task"),
                author_id=self.request.query_params.get("author"),
                is_deleted=parse_bool_query(
                    self.request.query_params.get("is_deleted"),
                    param_name="is_deleted",
                ),
                search=self.request.query_params.get("q"),
            )
        except ValueError as exc:
            raise ValidationError({"detail": str(exc)}) from exc

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        try:
            soft_delete_comment(comment=instance, actor=request.user)
        except DomainError as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        return Response(status=status.HTTP_204_NO_CONTENT)


def _activity_actor_id(request):
    raw = request.query_params.get("actor")
    if raw is None:
        return None
    # Match the integer IDs returned by the user endpoints; never send an
    # unbounded integer (or a username) into an ORM foreign-key lookup.
    value = raw.lstrip("0")
    if not value.isascii() or not value.isdecimal() or len(value) > 19 or int(value) > 2**63 - 1:
        raise ValidationError({"actor": "Expected a positive integer user ID."})
    return int(value)


class ActivityViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = ActivityLogSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [OrderingFilter]
    ordering_fields = ["created_at"]

    def get_queryset(self):
        return filter_activity_logs(
            get_user_activity(self.request.user),
            workspace_slug=self.request.query_params.get("workspace"),
            actor_id=_activity_actor_id(self.request),
            action=self.request.query_params.get("action"),
            target_type=self.request.query_params.get("target_type"),
        )


class WorkspaceActivityAPIView(generics.ListAPIView):
    serializer_class = ActivityLogSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [OrderingFilter]
    ordering_fields = ["created_at"]

    def get_queryset(self):
        try:
            workspace = get_user_workspace_by_slug(
                slug=self.kwargs["slug"],
                user=self.request.user,
            )
        except Workspace.DoesNotExist as exc:
            raise Http404("Workspace not found.") from exc
        return filter_activity_logs(
            get_workspace_activity(workspace),
            actor_id=_activity_actor_id(self.request),
            action=self.request.query_params.get("action"),
            target_type=self.request.query_params.get("target_type"),
        )


class WorkspaceInvitationListCreateAPIView(generics.ListCreateAPIView):
    serializer_class = InvitationSerializer
    permission_classes = [WorkspaceInvitationPermission]

    def get_workspace(self):
        try:
            workspace = get_user_workspace_by_slug(
                slug=self.kwargs["slug"],
                user=self.request.user,
            )
        except Workspace.DoesNotExist as exc:
            raise Http404("Workspace not found.") from exc
        self.check_object_permissions(self.request, workspace)
        return workspace

    def get_queryset(self):
        return get_workspace_invitations(workspace=self.get_workspace(), user=self.request.user)

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["workspace"] = self.get_workspace()
        return context


class InvitationAcceptAPIView(generics.CreateAPIView):
    serializer_class = InvitationAcceptSerializer
    permission_classes = [IsAuthenticated]

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["token"] = self.kwargs["token"]
        return context

    def create(self, request, *args, **kwargs):
        try:
            get_invitation_by_token(token=kwargs["token"])
        except Invitation.DoesNotExist as exc:
            raise Http404("Invitation not found.") from exc
        return super().create(request, *args, **kwargs)


class WorkspaceMembershipDetailAPIView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = MembershipSerializer
    permission_classes = [MembershipManagementPermission]

    def get_object(self):
        try:
            workspace = get_user_workspace_by_slug(
                slug=self.kwargs["slug"],
                user=self.request.user,
            )
            membership = get_workspace_membership_by_id(
                workspace=workspace,
                membership_id=self.kwargs["membership_id"],
            )
        except (Workspace.DoesNotExist, Membership.DoesNotExist) as exc:
            raise Http404("Membership not found.") from exc
        self.check_object_permissions(self.request, membership)
        return membership

    def destroy(self, request, *args, **kwargs):
        membership = self.get_object()
        try:
            remove_membership(membership=membership, actor=request.user)
        except DomainError as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        return Response(status=status.HTTP_204_NO_CONTENT)


class WorkspaceInvitationRevokeAPIView(generics.DestroyAPIView):
    serializer_class = InvitationRevokeSerializer
    permission_classes = [WorkspaceInvitationPermission]

    def get_object(self):
        try:
            workspace = get_user_workspace_by_slug(
                slug=self.kwargs["slug"],
                user=self.request.user,
            )
            invitation = get_workspace_invitation_by_id(
                workspace=workspace,
                invitation_id=self.kwargs["invitation_id"],
            )
        except (Workspace.DoesNotExist, Invitation.DoesNotExist) as exc:
            raise Http404("Invitation not found.") from exc
        self.check_object_permissions(self.request, workspace)
        return invitation

    def destroy(self, request, *args, **kwargs):
        invitation = self.get_object()
        serializer = self.get_serializer(data={})
        serializer.context["invitation"] = invitation
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(status=status.HTTP_204_NO_CONTENT)


class WorkspaceOwnershipTransferAPIView(generics.CreateAPIView):
    serializer_class = WorkspaceOwnershipTransferSerializer
    permission_classes = [WorkspaceOwnershipTransferPermission]

    def get_workspace(self):
        try:
            workspace = get_user_workspace_by_slug(
                slug=self.kwargs["slug"],
                user=self.request.user,
            )
        except Workspace.DoesNotExist as exc:
            raise Http404("Workspace not found.") from exc
        self.check_object_permissions(self.request, workspace)
        return workspace

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["workspace"] = self.get_workspace()
        return context

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        workspace = serializer.save()
        return Response(serializer.to_representation(workspace), status=status.HTTP_200_OK)


class ProjectDetailAPIView(generics.RetrieveAPIView):
    serializer_class = ProjectSerializer
    permission_classes = [ProjectPermission]

    def get_object(self):
        try:
            project = get_workspace_project_by_slug(
                workspace_slug=self.kwargs["workspace_slug"],
                project_slug=self.kwargs["project_slug"],
                user=self.request.user,
            )
        except Project.DoesNotExist as exc:
            raise Http404("Project not found.") from exc
        self.check_object_permissions(self.request, project)
        return project


class ProjectArchiveAPIView(generics.CreateAPIView):
    serializer_class = ProjectArchiveSerializer
    permission_classes = [ProjectArchivePermission]
    action = "archive"

    def get_project(self):
        try:
            project = get_workspace_project_by_slug(
                workspace_slug=self.kwargs["workspace_slug"],
                project_slug=self.kwargs["project_slug"],
                user=self.request.user,
            )
        except Project.DoesNotExist as exc:
            raise Http404("Project not found.") from exc
        self.check_object_permissions(self.request, project)
        return project

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["project"] = self.get_project()
        context["action"] = self.action
        return context

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data={})
        serializer.is_valid(raise_exception=True)
        project = serializer.save()
        return Response(serializer.to_representation(project), status=status.HTTP_200_OK)


class ProjectUnarchiveAPIView(ProjectArchiveAPIView):
    action = "unarchive"


class TaskDetailAPIView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = TaskSerializer
    permission_classes = [TaskPermission]

    def get_object(self):
        try:
            task = get_project_task_by_slug(
                workspace_slug=self.kwargs["workspace_slug"],
                project_slug=self.kwargs["project_slug"],
                task_slug=self.kwargs["task_slug"],
                user=self.request.user,
            )
        except Task.DoesNotExist as exc:
            raise Http404("Task not found.") from exc
        self.check_object_permissions(self.request, task)
        return task

    def perform_destroy(self, instance):
        try:
            delete_task(task=instance, actor=self.request.user)
        except DomainPermissionError as exc:
            raise PermissionDenied(str(exc)) from exc
        except DomainError as exc:
            raise ValidationError({"detail": str(exc)}) from exc


class WorkspaceTagListCreateAPIView(generics.ListCreateAPIView):
    serializer_class = TaskTagSerializer
    permission_classes = [WorkspaceTagPermission]

    def get_workspace(self):
        try:
            workspace = get_user_workspace_by_slug(
                slug=self.kwargs["slug"],
                user=self.request.user,
            )
        except Workspace.DoesNotExist as exc:
            raise Http404("Workspace not found.") from exc
        self.check_object_permissions(self.request, workspace)
        return workspace

    def get_queryset(self):
        return get_workspace_tags(workspace=self.get_workspace())

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["workspace"] = self.get_workspace()
        return context


class WorkspaceTagDetailAPIView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = TaskTagSerializer
    permission_classes = [WorkspaceTagPermission]

    def get_workspace(self):
        try:
            workspace = get_user_workspace_by_slug(
                slug=self.kwargs["slug"],
                user=self.request.user,
            )
        except Workspace.DoesNotExist as exc:
            raise Http404("Workspace not found.") from exc
        return workspace

    def get_object(self):
        workspace = self.get_workspace()
        try:
            tag = get_workspace_tag_by_id(
                workspace=workspace,
                tag_id=self.kwargs["tag_id"],
            )
        except TaskTag.DoesNotExist as exc:
            raise Http404("Tag not found.") from exc
        self.check_object_permissions(self.request, tag)
        return tag

    def perform_destroy(self, instance):
        try:
            delete_task_tag(tag=instance, actor=self.request.user)
        except DomainError as exc:
            raise ValidationError({"detail": str(exc)}) from exc


class TaskChecklistListCreateAPIView(generics.ListCreateAPIView):
    serializer_class = TaskChecklistItemSerializer
    permission_classes = [TaskChecklistPermission]

    def get_task(self):
        try:
            task = get_project_task_by_slug(
                workspace_slug=self.kwargs["workspace_slug"],
                project_slug=self.kwargs["project_slug"],
                task_slug=self.kwargs["task_slug"],
                user=self.request.user,
                include_details=False,
            )
        except Task.DoesNotExist as exc:
            raise Http404("Task not found.") from exc
        self.check_object_permissions(self.request, task)
        return task

    def get_queryset(self):
        return get_task_checklist_items(task=self.get_task())

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["task"] = self.get_task()
        return context


class TaskChecklistItemDetailAPIView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = TaskChecklistItemSerializer
    permission_classes = [TaskChecklistPermission]

    def get_task(self):
        try:
            task = get_project_task_by_slug(
                workspace_slug=self.kwargs["workspace_slug"],
                project_slug=self.kwargs["project_slug"],
                task_slug=self.kwargs["task_slug"],
                user=self.request.user,
                include_details=False,
            )
        except Task.DoesNotExist as exc:
            raise Http404("Task not found.") from exc
        return task

    def get_object(self):
        task = self.get_task()
        try:
            item = get_task_checklist_item_by_id(
                task=task,
                item_id=self.kwargs["item_id"],
            )
        except TaskChecklistItem.DoesNotExist as exc:
            raise Http404("Checklist item not found.") from exc
        self.check_object_permissions(self.request, item)
        return item

    def perform_destroy(self, instance):
        try:
            delete_checklist_item(item=instance, actor=self.request.user)
        except DomainError as exc:
            raise ValidationError({"detail": str(exc)}) from exc


class TaskChecklistItemToggleAPIView(generics.GenericAPIView):
    serializer_class = TaskChecklistItemSerializer
    permission_classes = [TaskChecklistPermission]

    def get_task(self):
        try:
            task = get_project_task_by_slug(
                workspace_slug=self.kwargs["workspace_slug"],
                project_slug=self.kwargs["project_slug"],
                task_slug=self.kwargs["task_slug"],
                user=self.request.user,
                include_details=False,
            )
        except Task.DoesNotExist as exc:
            raise Http404("Task not found.") from exc
        return task

    def post(self, request, *args, **kwargs):
        task = self.get_task()
        try:
            item = get_task_checklist_item_by_id(
                task=task,
                item_id=self.kwargs["item_id"],
            )
        except TaskChecklistItem.DoesNotExist as exc:
            raise Http404("Checklist item not found.") from exc
        self.check_object_permissions(self.request, item)
        try:
            updated_item = toggle_checklist_item(item=item, actor=request.user)
        except DomainError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(self.get_serializer(updated_item).data, status=status.HTTP_200_OK)


class TaskChecklistReorderAPIView(generics.CreateAPIView):
    serializer_class = TaskChecklistReorderSerializer
    permission_classes = [TaskChecklistPermission]

    def get_task(self):
        try:
            task = get_project_task_by_slug(
                workspace_slug=self.kwargs["workspace_slug"],
                project_slug=self.kwargs["project_slug"],
                task_slug=self.kwargs["task_slug"],
                user=self.request.user,
                include_details=False,
            )
        except Task.DoesNotExist as exc:
            raise Http404("Task not found.") from exc
        self.check_object_permissions(self.request, task)
        return task

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["task"] = self.get_task()
        return context

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        items = serializer.save()
        return Response(
            TaskChecklistItemSerializer(items, many=True).data,
            status=status.HTTP_200_OK,
        )


class TaskArchiveAPIView(generics.CreateAPIView):
    serializer_class = TaskArchiveSerializer
    permission_classes = [TaskArchivePermission]
    action = "archive"

    def get_task(self):
        try:
            task = get_project_task_by_slug(
                workspace_slug=self.kwargs["workspace_slug"],
                project_slug=self.kwargs["project_slug"],
                task_slug=self.kwargs["task_slug"],
                user=self.request.user,
            )
        except Task.DoesNotExist as exc:
            raise Http404("Task not found.") from exc
        self.check_object_permissions(self.request, task)
        return task

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["task"] = self.get_task()
        context["action"] = self.action
        return context

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data={})
        serializer.is_valid(raise_exception=True)
        task = serializer.save()
        return Response(serializer.to_representation(task), status=status.HTTP_200_OK)


class TaskRestoreAPIView(TaskArchiveAPIView):
    action = "restore"


class TaskBulkUpdateAPIView(generics.CreateAPIView):
    serializer_class = TaskBulkUpdateSerializer
    permission_classes = [IsAuthenticated]

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = serializer.save()
        return Response(serializer.to_representation(payload), status=status.HTTP_200_OK)
