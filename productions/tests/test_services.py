import pytest
from productions.models import Project, CutUnit
from productions.services import add_variation_to_film, get_published_files_for_cutunit
from productions.tests.factories import CutUnitFactory
from tasks.tests.factories import TaskFactory, VersionFactory
from files.tests.factories import FileFactory


@pytest.mark.django_db
def test_get_published_files_for_cutunit_returns_only_publish_and_master_roles():
    cut_unit = CutUnitFactory()
    task = TaskFactory(cut_unit=cut_unit)
    version = VersionFactory(task=task)

    publish_file = FileFactory(role="publish")
    master_file = FileFactory(role="master")
    wip_file = FileFactory(role="wip")
    version.files.set([publish_file, master_file, wip_file])

    result = get_published_files_for_cutunit(cut_unit)

    assert set(result) == {publish_file, master_file}


@pytest.mark.django_db
def test_get_published_files_for_cutunit_empty_when_no_versions():
    cut_unit = CutUnitFactory()
    task = TaskFactory(cut_unit=cut_unit)

    result = get_published_files_for_cutunit(cut_unit)
    assert not result.exists()


@pytest.mark.django_db
def test_get_published_files_for_cutunit_returns_all_versions():
    cut_unit = CutUnitFactory()
    task = TaskFactory(cut_unit=cut_unit)
    version1 = VersionFactory(task=task, version=1)
    version2 = VersionFactory(task=task, version=2)

    publish_file1 = FileFactory(role="publish")
    master_file1 = FileFactory(role="master")
    wip_file1 = FileFactory(role="wip")
    version1.files.set([publish_file1, master_file1, wip_file1])

    publish_file2 = FileFactory(role="publish")
    master_file2 = FileFactory(role="master")
    wip_file2 = FileFactory(role="wip")
    version2.files.set([publish_file2, master_file2, wip_file2])

    result = get_published_files_for_cutunit(cut_unit)

    assert len(result) == 4
