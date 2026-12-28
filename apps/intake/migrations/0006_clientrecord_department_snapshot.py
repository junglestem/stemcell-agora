from django.db import migrations, models


def seed_department_snapshots(apps, schema_editor):
    """Copy the canonical RBAC list onto intake records that predate the snapshot.

    Those records are test data. Selections stay as stored: their codes were
    already the registry keys, and dropping them is unnecessary. The wrong
    "Client Service" label was a render-time alias, not a stored key.
    """
    from apps.access.services import BUILTIN_DEPARTMENTS

    snapshot = [{"code": code, "name": name} for code, name in BUILTIN_DEPARTMENTS]
    ClientRecord = apps.get_model("intake", "ClientRecord")
    ClientRecord.objects.using(schema_editor.connection.alias).update(department_snapshot=snapshot)


class Migration(migrations.Migration):

    dependencies = [
        ("intake", "0005_calendly_booking"),
    ]

    operations = [
        migrations.AddField(
            model_name="clientrecord",
            name="department_snapshot",
            field=models.JSONField(default=list),
        ),
        migrations.RunPython(seed_department_snapshots, migrations.RunPython.noop),
    ]
