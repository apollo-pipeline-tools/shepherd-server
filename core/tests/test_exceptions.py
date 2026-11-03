from django.core.exceptions import ValidationError
from rest_framework.test import APIRequestFactory
from rest_framework.views import APIView
from rest_framework.exceptions import NotFound

from naming import NamingError

factory = APIRequestFactory()


def _call(exc):
    class Boom(APIView):
        permission_classes = []
        authentication_classes = []

        def get(self, request):
            raise exc

    return Boom.as_view()(factory.get("/boom/"))


def test_naming_error_maps_to_400():
    resp = _call(NamingError("token {x} is unknown"))
    assert resp.status_code == 400
    assert resp.data == {"detail": "token {x} is unknown", "code": "naming_error"}


def test_django_validation_error_plain_message():
    resp = _call(ValidationError("bad thing"))
    assert resp.status_code == 400
    assert resp.data == {"detail": ["bad thing"], "code": "invalid"}


def test_django_validation_error_with_dict():
    resp = _call(ValidationError({"name": ["too short"]}))
    assert resp.status_code == 400
    assert resp.data == {"name": ["too short"]}


def test_dict_error_on_field_called_code_is_returned_as_is():
    resp = _call(ValidationError({"code": ["taken"]}))
    assert resp.data == {"code": ["taken"]}


def test_other_exceptions_use_drf_default():
    resp = _call(NotFound("nope"))
    assert resp.status_code == 404
    assert resp.data == {"detail": "nope"}
