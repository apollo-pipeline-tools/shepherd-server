import pytest
from django.core.management import CommandError, call_command

from files.models import FileType
from productions.models import CutUnit, Project
from tasks.models import PriorityLevel, Task, TaskStatus, TaskType
from users.models import Department, Role, User

MODELS = (Role, User, Department, Project, CutUnit, TaskType, TaskStatus, PriorityLevel, FileType, Task)


def counts():
    return {m.__name__: m.objects.count() for m in MODELS}


@pytest.mark.django_db
def test_seed_dev_creates_the_sample_data_and_prints_ids(settings, capsys):
    settings.DEBUG = True
    call_command("seed_dev")
    out = capsys.readouterr().out

    user = User.objects.get(email="artist@dev.local")
    assert user.check_password("dev") and user.is_admin and user.is_active
    project = Project.objects.get(code="prj")
    assert user in project.team.all() and project.root_dir == "prj"
    shot = CutUnit.objects.get(name="sh0100")
    assert (shot.type, shot.parent.name, shot.parent.parent.name) == ("shot", "sq010", "ep01")
    assert {c.project for c in CutUnit.objects.all()} == {project}
    task = Task.objects.get(cut_unit=shot)
    assert task.type.short_name == "anm" and task.status.short_name == "wip"
    assert project.task_types.filter(pk=task.type_id).exists()
    assert project.task_statuses.filter(pk=task.status_id).exists()
    assert {f.name: f.extensions for f in FileType.objects.all()} == {
        "maya_scene": ["ma"], "alembic": ["abc"], "texture_set": ["exr", "tx", "png"],
    }
    for obj in (user, project, shot, task):
        assert str(obj.id) in out


@pytest.mark.django_db
def test_seed_dev_twice_creates_nothing_new(settings, capsys):
    settings.DEBUG = True
    call_command("seed_dev")
    before = counts()
    capsys.readouterr()
    call_command("seed_dev")
    assert counts() == before
    out = capsys.readouterr().out
    assert "Done: 0 created" in out and "created " not in out.replace("0 created", "")


@pytest.mark.django_db
def test_seed_dev_keeps_an_existing_users_password(settings):
    settings.DEBUG = True
    call_command("seed_dev")
    user = User.objects.get(email="artist@dev.local")
    user.set_password("changed")
    user.save()
    call_command("seed_dev")
    user.refresh_from_db()
    assert user.check_password("changed")


@pytest.mark.django_db
def test_seed_dev_refuses_without_debug(settings):
    settings.DEBUG = False
    with pytest.raises(CommandError, match="DEBUG"):
        call_command("seed_dev")
    assert not User.objects.filter(email="artist@dev.local").exists()
    assert Project.objects.count() == 0
