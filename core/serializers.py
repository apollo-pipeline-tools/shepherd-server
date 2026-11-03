from rest_framework import serializers

from core.fields import NameField
from core.services import scope_queryset


class NameSerializerField(serializers.CharField):
    """Lowercases before validators run, so the API stores and returns lowercase."""

    def to_internal_value(self, data):
        return super().to_internal_value(data).lower()


class NameFieldsMixin:
    """Maps core.fields.NameField to NameSerializerField on a ModelSerializer."""

    serializer_field_mapping = {
        **serializers.ModelSerializer.serializer_field_mapping,
        NameField: NameSerializerField,
    }


class ScopedRelatedFieldsMixin:
    """
    Limit writable related fields to rows the requesting user can see.

    DRF validates related ids against the field's queryset, so an
    out-of-scope id gets the same "object does not exist" 400 as a missing
    one -- nothing about other projects leaks.

      scoped_fields = {field name: dotted path of the viewset whose scoping applies}

    Dotted paths, not classes, because views import serializers.
    """

    scoped_fields = {}  # noqa: RUF012

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get("request")
        if request is None:
            return fields
        for name, viewset in self.scoped_fields.items():
            field = fields.get(name)
            if field is None or field.read_only:
                continue
            target = getattr(field, "child_relation", field)  # many=True fields
            target.queryset = scope_queryset(request, target.queryset, viewset)
        return fields


class ImmutableFieldsMixin:
    """Fields writable on create only, e.g. the parent task of a comment."""

    immutable_fields = ()

    def get_fields(self):
        fields = super().get_fields()
        if self.instance is not None:
            for name in self.immutable_fields:
                if name in fields:
                    fields[name].read_only = True
        return fields


class ClientHiddenFieldsMixin:
    """Drop internal fields from the output when the requesting user is a client."""

    client_hidden_fields = ()

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        if getattr(getattr(request, "user", None), "is_client", False):
            for name in self.client_hidden_fields:
                data.pop(name, None)
        return data
