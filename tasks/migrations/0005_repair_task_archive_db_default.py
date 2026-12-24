from copy import copy

from django.db import migrations, models


def repair_archive_db_default(apps, schema_editor):
    """Repair databases that ran 0003 before it had a persistent SQL default."""
    task = apps.get_model("tasks", "Task")
    field = task._meta.get_field("is_archived")
    with schema_editor.connection.cursor() as cursor:
        columns = schema_editor.connection.introspection.get_table_description(
            cursor, task._meta.db_table
        )
    column = next(column for column in columns if column.name == field.column)
    if column.default is not None:
        # Fresh installations already have the default as part of 0003.
        return

    previous_field = copy(field)
    previous_field.db_default = models.NOT_PROVIDED
    schema_editor.alter_field(task, previous_field, field)


class Migration(migrations.Migration):
    dependencies = [("tasks", "0004_tasktag_unique_tag_name_ci_per_workspace")]

    operations = [
        # The state is already correct in 0003. Never remove this compatibility
        # default when reversing just the repair operation.
        migrations.RunPython(repair_archive_db_default, migrations.RunPython.noop),
    ]
