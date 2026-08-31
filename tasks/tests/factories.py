import factory
from factory.django import DjangoModelFactory

from tasks.models import (
    CommitCounter,
    PriorityLevel,
    TaskType,
    TaskStatus,
    Task,
    Version,
    Commit,
    VersionCounter,
)
from users.tests.factories import UserFactory, DepartmentFactory


class PriorityLevelFactory(DjangoModelFactory):
    class Meta:
        model = PriorityLevel

    name = factory.Sequence(lambda n: f"Priority {n}")
    rank = 1
    color = "#000000"


class TaskTypeFactory(DjangoModelFactory):
    class Meta:
        model = TaskType

    name = factory.Sequence(lambda n: f"TaskType {n}")
    short_name = factory.Sequence(lambda n: f"tt{n}")
    color = "#000000"
    department = factory.SubFactory(DepartmentFactory)
    dcc_tool = "maya"
    type = "production"
    rank = 1


class TaskStatusFactory(DjangoModelFactory):
    class Meta:
        model = TaskStatus

    name = factory.Sequence(lambda n: f"Status {n}")
    short_name = factory.Sequence(lambda n: f"st{n}")
    color = "#000000"
    priority = 1


class TaskFactory(DjangoModelFactory):
    class Meta:
        model = Task

    type = factory.SubFactory(TaskTypeFactory)
    status = factory.SubFactory(TaskStatusFactory)
    priority = factory.SubFactory(PriorityLevelFactory)
    cut_unit = None
    asset_variation = None


class VersionFactory(DjangoModelFactory):
    class Meta:
        model = Version

    task = factory.SubFactory(TaskFactory)
    version = factory.Sequence(lambda n: n + 1)
    person = factory.SubFactory(UserFactory)
    publish_status = "pending"


class VersionCounterFactory(DjangoModelFactory):
    class Meta:
        model = VersionCounter

    task = factory.SubFactory(TaskFactory)
    current = 1


class CommitCounterFactory(DjangoModelFactory):
    class Meta:
        model = CommitCounter

    task = factory.SubFactory(TaskFactory)
    current = 1


class CommitFactory(DjangoModelFactory):
    class Meta:
        model = Commit

    task = factory.SubFactory(TaskFactory)
    number = factory.Sequence(lambda n: n + 1)
    person = factory.SubFactory(UserFactory)
