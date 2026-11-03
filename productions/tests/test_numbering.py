import threading

import pytest
from django.db import IntegrityError, connection, transaction
from django.urls import reverse
from rest_framework import status

from productions.models import Asset, Variation
from productions.tests.factories import (
    AssetFactory,
    AssetTypeFactory,
    ProjectFactory,
    VariationFactory,
)
from users.tests.factories import AdminRoleFactory, UserFactory


def _make_asset(project, atype, name="bush"):
    return Asset.objects.create(project=project, type=atype, name=name)


@pytest.mark.django_db
def test_asset_sequence_counts_up_from_one():
    project, atype = ProjectFactory(), AssetTypeFactory()
    seqs = [_make_asset(project, atype).sequence for _ in range(3)]
    assert seqs == [1, 2, 3]


@pytest.mark.django_db
def test_asset_sequence_is_per_name_and_per_project():
    p1, p2, atype = ProjectFactory(), ProjectFactory(), AssetTypeFactory()
    assert _make_asset(p1, atype, "bush").sequence == 1
    assert _make_asset(p1, atype, "tree").sequence == 1
    assert _make_asset(p2, atype, "bush").sequence == 1
    assert _make_asset(p1, atype, "bush").sequence == 2


@pytest.mark.django_db
def test_asset_sequence_ignores_explicit_value():
    project, atype = ProjectFactory(), AssetTypeFactory()
    asset = Asset.objects.create(project=project, type=atype, name="bush", sequence=7)
    assert asset.sequence == 1


@pytest.mark.django_db
def test_asset_sequence_never_reused_after_soft_delete():
    project, atype = ProjectFactory(), AssetTypeFactory()
    _make_asset(project, atype)
    second = _make_asset(project, atype)
    _make_asset(project, atype)
    second.soft_delete()
    assert _make_asset(project, atype).sequence == 4


@pytest.mark.django_db
def test_asset_name_compared_after_lowercasing():
    project, atype = ProjectFactory(), AssetTypeFactory()
    _make_asset(project, atype, "bush")
    assert _make_asset(project, atype, "Bush").sequence == 2


@pytest.mark.django_db
def test_asset_unique_constraint_backs_up_numbering():
    project, atype = ProjectFactory(), AssetTypeFactory()
    first = _make_asset(project, atype)
    with pytest.raises(IntegrityError), transaction.atomic():
        Asset.objects.filter(pk=first.pk).update(sequence=1)
        clone = _make_asset(project, atype)
        Asset.objects.filter(pk=clone.pk).update(sequence=1)


@pytest.mark.django_db
def test_asset_sequence_read_only_in_api(api_client):
    api_client.force_authenticate(user=UserFactory(role=AdminRoleFactory()))
    project, atype = ProjectFactory(), AssetTypeFactory()
    payload = {
        "project": str(project.id),
        "type": str(atype.id),
        "name": "bush",
        "sequence": 9,
    }
    for expected in (1, 2, 3):
        resp = api_client.post(reverse("asset-list"), payload)
        assert resp.status_code == status.HTTP_201_CREATED
        assert resp.data["sequence"] == expected


@pytest.mark.django_db
def test_variation_numbers_count_up_and_skip_soft_deleted():
    asset = AssetFactory()
    nums = [VariationFactory(head=asset).number for _ in range(3)]
    assert nums == [1, 2, 3]
    Variation.objects.get(head=asset, number=2).soft_delete()
    assert VariationFactory(head=asset).number == 4
    assert VariationFactory(head=AssetFactory()).number == 1


@pytest.mark.django_db
def test_variation_number_ignores_explicit_value():
    asset = AssetFactory()
    assert Variation.objects.create(head=asset, number=5).number == 1


@pytest.mark.django_db
def test_variation_number_read_only_in_api(api_client):
    api_client.force_authenticate(user=UserFactory(role=AdminRoleFactory()))
    asset = AssetFactory()
    for expected in (1, 2):
        resp = api_client.post(
            reverse("variation-list"), {"head": str(asset.id), "number": 9}
        )
        assert resp.status_code == status.HTTP_201_CREATED
        assert resp.data["number"] == expected


def _run_concurrently(fn, threads=4):
    barrier = threading.Barrier(threads)
    results, errors = [], []

    def worker():
        try:
            barrier.wait()
            results.append(fn())
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            connection.close()

    ts = [threading.Thread(target=worker) for _ in range(threads)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return results, errors


@pytest.mark.django_db(transaction=True)
def test_concurrent_asset_creates_get_distinct_sequences():
    project, atype = ProjectFactory(), AssetTypeFactory()
    results, errors = _run_concurrently(lambda: _make_asset(project, atype).sequence)
    assert not errors
    assert sorted(results) == [1, 2, 3, 4]


@pytest.mark.django_db(transaction=True)
def test_concurrent_variation_creates_get_distinct_numbers():
    asset = AssetFactory()
    results, errors = _run_concurrently(
        lambda: Variation.objects.create(head=asset).number
    )
    assert not errors
    assert sorted(results) == [1, 2, 3, 4]
