from django_filters import FilterSet, UUIDFilter

from productions.models import Variation


class VariationFilter(FilterSet):
    asset = UUIDFilter(field_name="head")

    class Meta:
        model = Variation
        fields = ["asset"]  # noqa: RUF012
