import pytest
from django.db import IntegrityError, transaction
from django.core.exceptions import ValidationError

from tasks.models import Commit, Comment
from tasks.tests.factories import TaskFactory, VersionFactory
from productions.tests.factories import (
    CutUnitFactory,
    VariationFactory,
    AssetTypeFactory,
    AssetFactory,
)
from users.tests.factories import UserFactory, AdminRoleFactory, RoleFactory


@pytest.mark.django_db
def test_task_requires_exactly_one_of_cutunit_or_variation():
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            TaskFactory(cut_unit=None, asset_variation=None)


@pytest.mark.django_db
def test_task_parent_property_returns_cutunit_when_set():
    cut_unit = CutUnitFactory()
    task = TaskFactory(cut_unit=cut_unit)
    assert task.parent == cut_unit


@pytest.mark.django_db
def test_task_parent_property_returns_variation_when_set():
    variation = VariationFactory()
    task = TaskFactory(cut_unit=None, asset_variation=variation)
    assert task.parent == variation


@pytest.mark.django_db
def test_task_project_property_traverses_parent():
    cut_unit = CutUnitFactory()
    task = TaskFactory(cut_unit=cut_unit, asset_variation=None)
    assert task.project == cut_unit.project


@pytest.mark.django_db
def test_task_subscribers_is_union_of_assignees_and_watchers():
    user1 = UserFactory()
    user2 = UserFactory()
    cut_unit = CutUnitFactory()
    task = TaskFactory(cut_unit=cut_unit)
    task.assignee.set([user1])
    task.watcher.set([user2])
    assert len(task.subscribers) == 2
    subscriber_ids = {u.id for u in task.subscribers}
    assert subscriber_ids == {user1.id, user2.id}


@pytest.mark.django_db
def test_commit_is_pushed_false_when_no_version():
    task = TaskFactory(cut_unit=CutUnitFactory(), asset_variation=None)
    person = UserFactory()
    commit = Commit.objects.create(task=task, number=1, person=person)
    assert commit.is_pushed is False


@pytest.mark.django_db
def test_commit_is_pushed_true_when_version_set():
    task = TaskFactory(cut_unit=CutUnitFactory(), asset_variation=None)
    person = UserFactory()
    version = VersionFactory(task=task, person=person)
    commit = Commit.objects.create(task=task, number=1, person=person, version=version)
    assert commit.is_pushed is True


@pytest.mark.django_db
def test_comment_clean_rejects_version_from_different_task():
    task_a = TaskFactory(cut_unit=CutUnitFactory(), asset_variation=None)
    task_b = TaskFactory(cut_unit=CutUnitFactory(), asset_variation=None)
    version_of_b = VersionFactory(task=task_b)
    person = UserFactory()

    comment = Comment(
        task=task_a, version=version_of_b, text="mismatched", author=person
    )
    with pytest.raises(ValidationError):
        comment.save()  # Comment.save() calls full_clean() internally
