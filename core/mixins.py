from django.db import transaction, IntegrityError
from rest_framework.response import Response
import functools
from core.models import IdempotencyKey

IDEMPOTENCY_HEADER = "Idempotency-Key"


class IdempotentCreateMixin:
    """
    Mix into any view using DRF's CreateModelMixin (or ModelViewSet) to make
    its POST safe to retry.

    If the client sends an Idempotency-Key header:
      - a prior successful request with that key returns the original
        response verbatim, without re-running create() at all
      - otherwise create() runs normally, and its result is recorded in the
        *same* transaction as the object being created — so a request that
        fails before commit leaves no key behind (safe to retry fresh), and
        one that fails after commit is guaranteed to have its key stored
        (retry finds it, doesn't duplicate)

    Requests with no header are untouched — idempotency is opt-in per call,
    not forced on every client.
    """

    def create(self, request, *args, **kwargs):
        key = request.headers.get(IDEMPOTENCY_HEADER)
        if not key:
            return super().create(request, *args, **kwargs)

        existing = IdempotencyKey.objects.filter(key=key, user=request.user).first()
        if existing:
            return Response(existing.response_body, status=existing.response_status)

        try:
            with transaction.atomic():
                response = super().create(request, *args, **kwargs)
                IdempotencyKey.objects.create(
                    key=key,
                    user=request.user,
                    endpoint=request.path,
                    response_status=response.status_code,
                    response_body=response.data,
                )
        except IntegrityError:
            # Lost a race to a concurrent identical request — its key won,
            # fetch and return *its* result instead of erroring.
            existing = IdempotencyKey.objects.get(key=key, user=request.user)
            return Response(existing.response_body, status=existing.response_status)

        return response


def idempotent(view_method):
    """
    Decorator for any DRF view method that creates/mutates a resource with a
    side effect that shouldn't be duplicated on retry — a custom post(), or
    an @action-decorated ViewSet method. Same behavior as
    IdempotentCreateMixin, just applicable to arbitrary handlers instead of
    only create().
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
