import django.db.models.deletion
from django.db import migrations, models
from django.db.models import Q


def backfill_task(apps, schema_editor):
    """File.task from the task of the file's first linked version. Deletes nothing."""
    File = apps.get_model("files", "File")
    Version = apps.get_model("tasks", "Version")
    orphans = []
    for file in File.objects.filter(task__isnull=True):
        version = Version.objects.filter(files=file).order_by("created_at").first()
        if version is None:
            orphans.append(str(file.pk))
            continue
        File.objects.filter(pk=file.pk).update(task_id=version.task_id)
    if orphans:
        raise RuntimeError(
            f"{len(orphans)} file(s) are not linked to any version, so their task "
            f"cannot be determined: {orphans[:20]}. Resolve them, then re-run."
        )


class Migration(migrations.Migration):
    dependencies = [
        ("files", "0003_initial"),
        ("tasks", "0002_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="file",
            name="task",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="files",
                to="tasks.task",
            ),
        ),
        migrations.AddField(
            model_name="file",
            name="source",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="derived",
                to="files.file",
            ),
        ),
        migrations.RunPython(backfill_task, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="file",
            name="task",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="files",
                to="tasks.task",
            ),
        ),
        migrations.AddConstraint(
            model_name="file",
            constraint=models.UniqueConstraint(
                condition=Q(("deleted_at__isnull", True), ("role", "master")),
                fields=("task",),
                name="one_active_master_per_task",
            ),
        ),
    ]
