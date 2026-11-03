from productions.models import CutUnit, Project, Variation
from users.models import User


def add_person_to_team(project: Project, user: User):
    project.team.add(user)


def remove_person_from_team(project: Project, user: User):
    project.team.remove(user)


def get_published_files_for_cutunit(cut_unit):
    """
    Files with role publish/master belonging to this cut unit's tasks.
    """
    from files.models import File

    return File.objects.filter(
        task__cut_unit=cut_unit,
        role__in=["publish", "master"],
    ).distinct()


def add_variation_to_film(instance: Variation, cut_unit: CutUnit):
    instance.cuts.add(cut_unit)
