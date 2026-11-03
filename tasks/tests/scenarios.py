from files.models import FileType
from productions.tests.factories import CutUnitFactory, ProjectFactory
from tasks.tests.factories import TaskFactory, TaskTypeFactory, VersionFactory


def shot_version(root_dir="/projects/prj", version=1, project_code="prj"):
    """A version of an animation task on shot sh010, plus an 'ma' file type."""
    project = ProjectFactory(code=project_code, root_dir=root_dir)
    shot = CutUnitFactory(project=project, name="sh010", type="shot")
    task = TaskFactory(cut_unit=shot, type=TaskTypeFactory(short_name="anm"))
    FileType.objects.get_or_create(
        name="ma", defaults={"extensions": ["ma", "mb"], "package": False}
    )
    return VersionFactory(task=task, version=version)
