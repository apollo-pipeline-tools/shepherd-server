from django.db import transaction, IntegrityError
from rest_framework.response import Response
import functools
from core.models import IdempotencyKey

IDEMPOTENCY_HEADER = "Idempotency-Key"


def idempotent(view_method):
    """
    Decorator for any DRF view method that creates/mutates a resource with a
    side effect that shouldn't be duplicated on retry — a custom post(), or
    an @action-decorated ViewSet method or create().

    With an Idempotency-Key header, a prior success (status < 400) for the same
    (key, user) is replayed verbatim without running the handler. Failures are
    not cached, so they can be retried. No header: untouched.
    """

    @functools.wraps(view_method)
    def wrapper(self, request, *args, **kwargs):
        key = request.headers.get(IDEMPOTENCY_HEADER)
        if not key:
            return view_method(self, request, *args, **kwargs)

        existing = IdempotencyKey.objects.filter(key=key, user=request.user).first()
        if existing:

            return Response(existing.response_body, status=existing.response_status)

        try:
            with transaction.atomic():
                response = view_method(self, request, *args, **kwargs)
                # only memoize real success -- a failed attempt should be retriable, not permanently cached
                if response.status_code < 400:
                    IdempotencyKey.objects.create(
                        key=key,
                        user=request.user,
                        endpoint=request.path,
                        response_status=response.status_code,
                        response_body=response.data,
                    )
        except IntegrityError:
            existing = IdempotencyKey.objects.get(key=key, user=request.user)
            return Response(existing.response_body, status=existing.response_status)

        return response

    return wrapper
