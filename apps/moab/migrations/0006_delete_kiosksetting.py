from django.db import migrations


class Migration(migrations.Migration):
    """Drop KioskSetting from Django state only.

    Expand/contract (docs/deploy.md, Deploy sequence): the release applies
    migrations before the new web build starts, and a failed pre-deploy keeps
    the previous build serving. That build still queries
    moab_local.access_kiosksetting while rendering /login, so the table and
    the moab_app grant stay. The contract drop is a later release, after that
    build is retired.
    """

    dependencies = [
        ("moab", "0005_chess"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.DeleteModel(name="KioskSetting"),
            ],
            database_operations=[],
        ),
    ]
