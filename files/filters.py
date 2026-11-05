from django_filters import FilterSet, UUIDFilter

from files.models import File


class FileFilter(FilterSet):
    # a file belongs to one task, which sits on a cut unit or an asset variation
    task = UUIDFilter(field_name="task")
    cut_unit = UUIDFilter(field_name="task__cut_unit")
    asset_variation = UUIDFilter(field_name="task__asset_variation")

    class Meta:
        model = File
        fields = ["type", "role", "upload_status", "source"]  # noqa: RUF012
