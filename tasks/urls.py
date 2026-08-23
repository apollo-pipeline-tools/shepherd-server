from django.urls import path, include
from rest_framework.routers import DefaultRouter
from tasks.views import (
    PriorityLevelViewSet,
    TaskTypeViewSet,
    TaskStatusViewSet,
    TaskViewSet,
    VersionViewSet,
    CommitViewSet,
    CommentViewSet,
    CheckListViewSet,
)

router = DefaultRouter()
router.register("tasks", TaskViewSet, basename="task")
router.register("versions", VersionViewSet, basename="version")
router.register("commits", CommitViewSet, basename="commit")
router.register("comments", CommentViewSet, basename="comment")
router.register("checklist", CheckListViewSet, basename="checklistitem")
router.register("taskstatuses", TaskStatusViewSet, basename="taskstatus")
router.register("tasktypes", TaskTypeViewSet, basename="tasktype")
router.register("prioritylevels", PriorityLevelViewSet, basename="prioritylevel")

urlpatterns = [path("", include(router.urls))]
