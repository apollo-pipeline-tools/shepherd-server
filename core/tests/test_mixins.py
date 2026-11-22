import pytest
import threading
from rest_framework import mixins, viewsets, serializers, status
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework.response import Response
from rest_framework.decorators import action
from django.db import connection

from core.mixins import idempotent
from core.models import IdempotencyKey
from users.models import Department
from users.tests.factories import UserFactory

factory = APIRequestFactory()


class DepartmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Department
        fields = ["id", "name", "short_name", "color"]


class EchoCreateViewSet(mixins.CreateModelMixin, viewsets.GenericViewSet):
    queryset = Department.objects.all()
    serializer_class = DepartmentSerializer
    permission_classes = []

    @idempotent
    def create(self, request, *args, **kwargs):
        return super().create(request, *args, **kwargs)


class ActionViewSet(viewsets.GenericViewSet):
    queryset = Department.objects.none()
    permission_classes = []

    @action(detail=False, methods=["post"])
    @idempotent
    def maybe_fail(self, request):
        if request.data.get("should_fail"):
            return Response(
                {"detail": "forced failure"}, status=status.HTTP_400_BAD_REQUEST
            )
        return Response(
            {"ok": True, "echo": request.data.get("value")}, status=status.HTTP_200_OK
        )


def _request(data, key=None, user=None):
    headers = {"HTTP_IDEMPOTENCY_KEY": key} if key else {}
    req = factory.post("/fake/", data, **headers)
    if user:
        force_authenticate(req, user=user)
    return req


@pytest.mark.django_db
def test_first_request_without_key_runs_normally():
    user = UserFactory()
    view = EchoCreateViewSet.as_view({"post": "create"})
    req = _request(
        {"name": "Layout", "short_name": "lay", "color": "#111111"}, key=None, user=user
    )

    response = view(req)

    assert response.status_code == status.HTTP_201_CREATED
    assert Department.objects.filter(name="Layout").exists()
    assert not IdempotencyKey.objects.exists()


@pytest.mark.django_db
def test_request_with_new_key_creates_resource_and_stores_key():
    user = UserFactory()
    view = EchoCreateViewSet.as_view({"post": "create"})
    req = _request(
        {"name": "Rigging", "short_name": "rig", "color": "#222222"},
        key="key-1",
        user=user,
    )

    response = view(req)

    assert response.status_code == status.HTTP_201_CREATED
    stored = IdempotencyKey.objects.get(key="key-1", user=user)
    assert stored.response_status == status.HTTP_201_CREATED


@pytest.mark.django_db
def test_repeated_key_returns_original_response_without_rerunning():
    user = UserFactory()
    view = EchoCreateViewSet.as_view({"post": "create"})

    first = view(
        _request(
            {"name": "Lighting", "short_name": "lgt", "color": "#333333"},
            key="key-2",
            user=user,
        )
    )
    second = view(
        _request(
            {"name": "Lighting", "short_name": "lgt", "color": "#333333"},
            key="key-2",
            user=user,
        )
    )

    assert first.status_code == second.status_code == status.HTTP_201_CREATED
    assert first.data == second.data
    assert Department.objects.filter(name="Lighting").count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_requests_same_key_race_returns_consistent_result():
    user = UserFactory()
    view = EchoCreateViewSet.as_view({"post": "create"})
    key = "concurrent-key"
    n = 5
    barrier = threading.Barrier(n)
    results = []
    lock = threading.Lock()

    def worker(i):
        barrier.wait()
        try:
            resp = view(
                _request(
                    {
                        "name": f"ConcurrentDept-{i}",
                        "short_name": f"cd{i}",
                        "color": "#444444",
                    },
                    key=key,
                    user=user,
                )
            )
            with lock:
                results.append(resp.data)
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    names = {r["name"] for r in results}
    assert len(names) == 1
    assert Department.objects.filter(name__startswith="ConcurrentDept").count() == 1


@pytest.mark.django_db
def test_different_users_can_reuse_same_key_value():
    user_a = UserFactory()
    user_b = UserFactory()
    view = EchoCreateViewSet.as_view({"post": "create"})
    shared_key = "shared-across-users"

    resp_a = view(
        _request(
            {"name": "DeptA", "short_name": "da", "color": "#555555"},
            key=shared_key,
            user=user_a,
        )
    )
    resp_b = view(
        _request(
            {"name": "DeptB", "short_name": "db", "color": "#666666"},
            key=shared_key,
            user=user_b,
        )
    )

    assert resp_a.status_code == status.HTTP_201_CREATED
    assert resp_b.status_code == status.HTTP_201_CREATED
    assert resp_a.data["name"] != resp_b.data["name"]
    assert IdempotencyKey.objects.filter(key=shared_key).count() == 2


@pytest.mark.django_db
def test_idempotency_key_scoped_per_user():
    user_a = UserFactory()
    user_b = UserFactory()
    IdempotencyKey.objects.create(
        key="scoped-key",
        user=user_a,
        endpoint="/fake/",
        response_status=201,
        response_body={"name": "OnlyForA"},
    )

    view = EchoCreateViewSet.as_view({"post": "create"})
    resp_b = view(
        _request(
            {"name": "DeptForB", "short_name": "dfb", "color": "#777777"},
            key="scoped-key",
            user=user_b,
        )
    )

    assert resp_b.status_code == status.HTTP_201_CREATED
    assert resp_b.data["name"] == "DeptForB"


@pytest.mark.django_db
def test_idempotency_key_does_not_cache_a_failed_response():
    user = UserFactory()
    view = ActionViewSet.as_view({"post": "maybe_fail"})
    key = "retry-after-failure"

    first = view(_request({"should_fail": True}, key=key, user=user))
    assert first.status_code == status.HTTP_400_BAD_REQUEST
    assert not IdempotencyKey.objects.filter(key=key, user=user).exists()

    second = view(
        _request({"should_fail": False, "value": "now succeeds"}, key=key, user=user)
    )
    assert second.status_code == status.HTTP_200_OK
    assert second.data["echo"] == "now succeeds"
