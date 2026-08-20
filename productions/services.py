from tkinter import Variable

from productions.models import CutUnit, Project
from users.models import User


def add_person_to_team(project: Project, user: User):
    project.team.add(user)


def remove_person_from_team(project: Project, user, User):
    project.team.remove(user)


def get_published_files_for_cutunit(cut_unit):
    """
    Files with role publish/master reachable from this cut unit's tasks'
    versions.
    """
    from files.models import File

    return File.objects.filter(
        versions__task__cut_unit=cut_unit,
        role__in=["publish", "master"],
    ).distinct()


def add_variation_to_film(instance: Variable, cut_unit: CutUnit):
    instance.cuts.add(cut_unit)
