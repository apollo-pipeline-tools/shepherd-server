from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

from naming import NamingError


def exception_handler(exc, context):
    """Map domain exceptions to 400s; everything else is DRF's default."""
    if isinstance(exc, NamingError):
        return Response({"detail": str(exc), "code": "naming_error"}, status=400)
    if isinstance(exc, DjangoValidationError):
        if hasattr(exc, "error_dict"):
            body = exc.message_dict  # same shape as a DRF serializer error
        else:
            body = {"detail": exc.messages, "code": "invalid"}
        return Response(body, status=400)
    return drf_exception_handler(exc, context)
