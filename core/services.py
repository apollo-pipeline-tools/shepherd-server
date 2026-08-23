from django.core.exceptions import ValidationError

from tasks.models import Version


def generate_path(version: Version, role, file_type, export_name=None):

    if role == "export" and not export_name:
        raise ValidationError("export_name is required when role is 'export'.")

    from utils.naming import generate_filename, generate_folder_path

    context = {
        "task": version.task,
        "version": version.version,
        "role": role,
        "file_type": file_type,
        "export_name": export_name,
    }
    return {"name": generate_filename(context), "path": generate_folder_path(context)}
